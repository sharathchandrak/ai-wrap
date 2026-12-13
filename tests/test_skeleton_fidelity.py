"""Phase A1 Stage 1: deterministic primitives (captures, skeletons, fidelity gate, budget trim, hybrid overlay)."""

from __future__ import annotations

import os
import re
import sqlite3
from pathlib import Path

import pytest

from aiorch.compress import captures
from aiorch.compress.captures import (
    CaptureSlice,
    bound_capture_text,
    captures_dir,
    prune_captures,
    write_capture,
)
from aiorch.compress.fidelity import (
    check_diff_fidelity,
    check_log_fidelity,
    extract_error_signatures,
    extract_rename_sources,
)
from aiorch.compress.filtering import DiffFile
from aiorch.compress.ollama_client import OllamaOfflineError
from aiorch.compress.schemas import (
    DiffSummary,
    FileDigest,
    Hypothesis,
    LogSummary,
    enforce_budget,
    enforce_budget_with_notes,
)
from aiorch.compress.service import (
    OFFLINE_NOTE_PREFIX,
    CompressionOutcome,
    HybridRequest,
    render_compression_output,
    render_handoff_brief,
    run_hybrid_overlay,
)
from aiorch.compress.skeleton import (
    build_compact_diff_brief,
    build_diff_skeleton,
    build_log_skeleton,
    extract_log_prompt_context,
)
from aiorch.config import CompressionConfig
from aiorch.telemetry.db import connect
from tests.conftest import VALID_DIFF_JSON, VALID_LOG_JSON, mock_ollama_client

# --------------------------------------------------------------------------- helpers


def init_ctx(root: Path) -> Path:
    (root / ".ai-context").mkdir(parents=True, exist_ok=True)
    return root


def numbered_log(total: int, error_lines: dict[int, str]) -> str:
    return "\n".join(error_lines.get(i, f"filler line {i}") for i in range(1, total + 1))


def label_range(block_header: str) -> tuple[int, int]:
    match = re.search(r"\[(?:capture )?lines (\d+)-(\d+)\]", block_header)
    assert match, block_header
    return int(match.group(1)), int(match.group(2))


# --------------------------------------------------------------------------- captures: bounding


def test_small_capture_is_untouched_and_newline_normalized() -> None:
    sl = bound_capture_text("a\r\nb\rc\n", max_bytes=1000)
    assert sl.text == "a\nb\nc\n"
    assert not sl.truncated


def test_oversized_capture_keeps_line_mapping_exact() -> None:
    lines = [f"line {i} " + "x" * 20 for i in range(1, 3001)]
    text = "\n".join(lines)
    sl = bound_capture_text(text, max_bytes=4000)
    assert sl.truncated
    assert len(sl.text.encode("utf-8")) <= 4000
    assert sl.banner_lines == 1 and "omitted from 500KB capture" in sl.text
    cap = sl.text.split("\n")
    orig = text.split("\n")
    for k in range(1, sl.head_lines + 1):  # head lines keep their numbers
        assert cap[k - 1] == orig[k - 1]
    offset = sl.head_lines + sl.banner_lines - (sl.tail_orig_start - 1)
    for k in range(sl.tail_orig_start, len(orig) + 1):  # tail lines shift by a constant offset
        assert cap[k + offset - 1] == orig[k - 1]
    assert sl.omitted_lines == sl.tail_orig_start - 1 - sl.head_lines


def test_oversized_capture_never_splits_multibyte_characters() -> None:
    text = "\n".join("caf\u00e9 \u4e2d\u6587 " * 10 for _ in range(500))
    sl = bound_capture_text(text, max_bytes=2000)
    assert sl.truncated
    assert "\ufffd" not in sl.text
    assert len(sl.text.encode("utf-8")) <= 2000


def test_giant_single_line_falls_back_to_byte_clip_without_remapping() -> None:
    sl = bound_capture_text("x" * 5000, max_bytes=1000)
    assert sl.truncated and len(sl.text.encode("utf-8")) <= 1000
    assert sl.head_lines == 0
    assert sl.tail_orig_start == 2  # total_lines + 1: nothing can ever map into the tail


def test_cap_smaller_than_banner_falls_back_to_byte_clip() -> None:
    sl = bound_capture_text("\n".join(["row"] * 1000), max_bytes=100)
    assert sl.truncated and sl.head_lines == 0 and len(sl.text.encode("utf-8")) <= 100


def test_head_only_when_tail_has_no_newline_boundary() -> None:
    text = "\n".join(["head row"] * 400) + "\n" + "y" * 9000
    sl = bound_capture_text(text, max_bytes=2000)
    assert sl.truncated and len(sl.text.encode("utf-8")) <= 2000
    assert sl.head_lines > 0


# --------------------------------------------------------------------------- captures: storage


def test_write_capture_skips_uninitialized_repo(tmp_path: Path) -> None:
    path, sl = write_capture(tmp_path, kind="log", scrubbed_text="boom")
    assert path is None and sl.text == "boom"
    assert not (tmp_path / ".ai-context").exists()


def test_write_capture_windows_safe_name_and_relative_path(tmp_path: Path) -> None:
    init_ctx(tmp_path)
    path, _ = write_capture(tmp_path, kind="tier0", scrubbed_text="line1\nline2")
    assert path is not None and path.startswith(".ai-context/local/logs/captures/")
    name = path.rsplit("/", 1)[-1]
    assert re.fullmatch(r"\d{8}T\d{6}Z-tier0-[0-9a-f]{6}\.log", name)
    assert (captures_dir(tmp_path) / name).read_text(encoding="utf-8") == "line1\nline2"


@pytest.mark.parametrize("posix", [True, False])
def test_write_capture_both_platform_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, posix: bool) -> None:
    monkeypatch.setattr(captures, "_POSIX", posix)
    init_ctx(tmp_path)
    path, _ = write_capture(tmp_path, kind="diff", scrubbed_text="data")
    assert path is not None
    assert (tmp_path / path).read_text(encoding="utf-8") == "data"


def test_write_capture_evicts_oldest_but_never_the_new_file(tmp_path: Path) -> None:
    init_ctx(tmp_path)
    written = [write_capture(tmp_path, kind="log", scrubbed_text=f"n{i}", max_files=3)[0] for i in range(6)]
    remaining = sorted(p.name for p in captures_dir(tmp_path).glob("*.log"))
    assert len(remaining) == 3
    assert written[-1] is not None and written[-1].rsplit("/", 1)[-1] in remaining


def test_write_capture_total_bytes_cap(tmp_path: Path) -> None:
    init_ctx(tmp_path)
    for _ in range(5):
        write_capture(tmp_path, kind="log", scrubbed_text="z" * 400, max_total_bytes=1000)
    total = sum(p.stat().st_size for p in captures_dir(tmp_path).glob("*.log"))
    assert total <= 1000


def test_write_capture_clamps_single_file_to_total_cap(tmp_path: Path) -> None:
    init_ctx(tmp_path)
    path, sl = write_capture(
        tmp_path, kind="log", scrubbed_text="\n".join(["r"] * 5000), max_bytes=10**6, max_total_bytes=2000
    )
    assert path is not None and sl.truncated
    assert (tmp_path / path).stat().st_size <= 2000


def test_write_capture_fails_open_on_disk_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    init_ctx(tmp_path)

    def boom(_target: Path, _text: str) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(captures, "_write_private", boom)
    path, sl = write_capture(tmp_path, kind="log", scrubbed_text="abc")
    assert path is None and sl.text == "abc"


def test_eviction_ignores_non_log_files_directories_and_unlink_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    init_ctx(tmp_path)
    cap = captures_dir(tmp_path)
    cap.mkdir(parents=True)
    (cap / "keepme.txt").write_text("not a capture", encoding="utf-8")
    (cap / "sub.log").mkdir()
    for i in range(3):
        (cap / f"2020010{i}T000000Z-log-aaaaa{i}.log").write_text("old", encoding="utf-8")
    real_unlink = Path.unlink

    def flaky(self: Path, *args: object, **kwargs: object) -> None:
        if self.name.endswith("aaaaa0.log"):
            raise PermissionError("locked")
        real_unlink(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "unlink", flaky)
    path, _ = write_capture(tmp_path, kind="log", scrubbed_text="new", max_files=1)
    assert path is not None
    assert (cap / "keepme.txt").exists() and (cap / "sub.log").is_dir()
    assert (tmp_path / path).exists()


def test_eviction_skips_symlinked_logs(tmp_path: Path) -> None:
    init_ctx(tmp_path)
    cap = captures_dir(tmp_path)
    cap.mkdir(parents=True)
    target = tmp_path / "outside.txt"
    target.write_text("precious", encoding="utf-8")
    try:
        (cap / "20200101T000000Z-log-bbbbbb.log").symlink_to(target)
    except OSError:
        pytest.skip("symlinks unavailable on this host")
    write_capture(tmp_path, kind="log", scrubbed_text="x", max_files=1)
    prune_captures(tmp_path, cutoff_ts=None)
    assert target.read_text(encoding="utf-8") == "precious"


def test_prune_captures_cutoff_all_and_hooks_log_preserved(tmp_path: Path) -> None:
    init_ctx(tmp_path)
    assert prune_captures(tmp_path, cutoff_ts=None) == 0  # no captures dir yet
    first, _ = write_capture(tmp_path, kind="log", scrubbed_text="a")
    second, _ = write_capture(tmp_path, kind="log", scrubbed_text="b")
    assert first and second
    hooks_log = captures_dir(tmp_path).parent / "hooks.log"
    hooks_log.write_text("hook failure", encoding="utf-8")
    old = tmp_path / first
    os.utime(old, (1_000_000, 1_000_000))
    assert prune_captures(tmp_path, cutoff_ts=2_000_000) == 1  # only the ancient one
    assert not old.exists() and (tmp_path / second).exists()
    assert prune_captures(tmp_path, cutoff_ts=None) == 1
    assert hooks_log.read_text(encoding="utf-8") == "hook failure"


def test_prune_captures_tolerates_unlink_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    init_ctx(tmp_path)
    write_capture(tmp_path, kind="log", scrubbed_text="a")

    def deny(self: Path, *args: object, **kwargs: object) -> None:
        raise PermissionError("locked")

    monkeypatch.setattr(Path, "unlink", deny)
    assert prune_captures(tmp_path, cutoff_ts=None) == 0


# --------------------------------------------------------------------------- diff skeleton

PATCH_A = (
    "diff --git a/src/a.py b/src/a.py\nindex 1..2 100644\n--- a/src/a.py\n+++ b/src/a.py\n"
    "@@ -1,2 +1,3 @@ def alpha\n-old\n+new\n+newer\n context\n@@ -20 +21 @@ class Beta\n-x\n+y\n"
)
PATCH_B = "diff --git a/docs/g.md b/docs/g.md\n--- a/docs/g.md\n+++ b/docs/g.md\n@@ -1 +1 @@\n-a\n+b\n"


def test_diff_skeleton_counts_ignore_file_headers_and_list_every_file() -> None:
    files = [DiffFile("src/a.py", PATCH_A), DiffFile("docs/g.md", PATCH_B)]
    out = build_diff_skeleton(
        files, notes=["excluded <secret file> (secret/env file)"], capture_path="cap/x.log", budget_tokens=500
    )
    assert "Changed files (2): +4/-3" in out
    assert "- src/a.py (+3/-2)" in out and "- docs/g.md (+1/-1)" in out
    assert "@@ -1,2 +1,3 @@ def alpha" in out and "@@ -20 +21 @@ class Beta" in out
    assert "excluded <secret file>" in out
    assert out.rstrip().endswith("Raw scrubbed diff: cap/x.log")
    assert out.index("src/a.py") < out.index("docs/g.md")  # priority order preserved


def test_diff_skeleton_caps_hunks_with_explicit_footer() -> None:
    many = [DiffFile(f"src/f{i}.py", PATCH_A) for i in range(20)]
    out = build_diff_skeleton(many, notes=[], capture_path=None, budget_tokens=60)
    assert out.count("- src/f") == 20  # complete file list is never truncated
    assert re.search(r"\.\.\. \(\+\d+ files / \+\d+ hunks omitted\)", out)
    assert "Raw scrubbed diff" not in out


def test_diff_skeleton_is_ascii_safe_for_cp1252() -> None:
    out = build_diff_skeleton([DiffFile("src/a.py", PATCH_A)], notes=["n"], capture_path="p", budget_tokens=200)
    out.encode("cp1252")


def test_compact_diff_brief_is_capped() -> None:
    files = [DiffFile(f"src/f{i}.py", PATCH_A) for i in range(200)]
    brief = build_compact_diff_brief(files, notes=["x" * 50], max_chars=300)
    assert len(brief) <= 300 and brief.endswith("... (truncated)")
    short = build_compact_diff_brief(files[:1], notes=[], max_chars=2400)
    assert short.startswith("Changed files (1):") and "truncated" not in short


# --------------------------------------------------------------------------- log skeleton

TRACEBACK = (
    "Traceback (most recent call last):\n"
    '  File "app.py", line 3, in <module>\n'
    "    run()\n"
    "ModuleNotFoundError: No module named 'left_pad'"
)


def test_log_skeleton_labels_cluster_with_exact_one_based_range() -> None:
    log = numbered_log(30, {10: TRACEBACK})  # traceback spans lines 10-13
    out, notes = build_log_skeleton(log, budget_tokens=500, capture_path=None)
    header = out.split("\n")[0]
    start, end = label_range(header)
    assert start <= 10 and end >= 13
    assert "ModuleNotFoundError" in out and not notes


def test_log_skeleton_dedupes_identical_clusters() -> None:
    block = "ERROR boom happened\n"
    log = "ok\nok\n" + (block + "ok\n" * 12) * 4
    out, _ = build_log_skeleton(log, budget_tokens=500, capture_path="p")
    assert "repeated 4 times" in out
    assert out.count("ERROR boom happened") == 1
    assert out.rstrip().endswith("Raw scrubbed log: p")


@pytest.mark.parametrize(
    "line",
    [
        "app.py:12:1: F401 `os` imported but unused",
        "src/x.py:5: error: Incompatible types in assignment",
        "error[E0308]: mismatched types",
        "src/a.ts(3,1): error TS2345: bad arg",
        "--- FAIL: TestThing (0.00s)",
        "FAILED tests/test_a.py::test_x - assert 1 == 2",
        "panic: runtime error: index out of range",
        "npm ERR! code ELIFECYCLE",
        "ERROR tests/test_a.py",
        "Found 3 errors in 2 files",
        "Command not found",
    ],
)
def test_log_skeleton_recognizes_default_toolchain_failures(line: str) -> None:
    log = numbered_log(40, {20: line})
    out, notes = build_log_skeleton(log, budget_tokens=500, capture_path=None)
    assert line in out
    assert not any("no failure anchors" in n for n in notes)


def test_log_skeleton_ignores_passing_counters() -> None:
    log = "ERROR_COUNT = 0\n0 errors\ntest_error_handling PASSED\n" + "ok\n" * 50
    _, notes = build_log_skeleton(log, budget_tokens=2000, capture_path=None)
    assert any("no failure anchors" in n for n in notes)


def test_log_skeleton_anchorless_small_log_is_emitted_whole() -> None:
    out, notes = build_log_skeleton("alpha\nbeta\ngamma", budget_tokens=500, capture_path=None)
    assert out.startswith("[lines 1-3]") and "gamma" in out
    assert notes == ["no failure anchors matched; emitted full log"]


def test_log_skeleton_anchorless_large_log_uses_head_and_tail_slices() -> None:
    log = "\n".join(f"info row {i:04d}" for i in range(1, 2001))
    out, notes = build_log_skeleton(log, budget_tokens=100, capture_path=None)
    assert notes == ["no failure anchors matched; emitted head/tail slices"]
    assert "info row 0001" in out and "info row 2000" in out and "info row 1000" not in out
    headers = re.findall(r"\[lines (\d+)-(\d+)\]", out)
    assert len(headers) == 2 and int(headers[0][0]) == 1 and int(headers[1][1]) == 2000


def test_log_skeleton_budget_keeps_final_cluster_and_notes_omissions() -> None:
    log = "\n".join(
        f"ERROR distinct failure {i}\n" + "\n".join(f"detail {i} {j}" for j in range(5)) + "\n" + "pad\n" * 10
        for i in range(30)
    )
    out, notes = build_log_skeleton(log, budget_tokens=120, capture_path=None)
    assert "ERROR distinct failure 29" in out  # last cluster always survives
    assert any("omitted" in n and "cluster" in n for n in notes)


def test_log_skeleton_clips_oversized_single_cluster() -> None:
    log = "ERROR huge\n" + "\n".join(f"ERROR chain {i}" for i in range(400))
    out, _ = build_log_skeleton(log, budget_tokens=60, capture_path=None)
    assert "lines omitted)" in out


def test_log_skeleton_folds_consecutive_volatile_lines_and_keeps_trailing_assertion() -> None:
    volatile_lines = [
        f"2026-12-13T01:55:{i % 60:02d}.123Z ERROR [worker-0x{0x7FFEE4B2A100 + i:x}] "
        f"request=550e8400-e29b-41d4-a716-44665544{i:04d} failed to parse rule payload at src/scoring.ts:62"
        for i in range(65)
    ]
    log = "\n".join(
        [
            "stderr | tests/volatileFail.test.ts",
            *volatile_lines,
            "FAIL tests/volatileFail.test.ts > volatileFail",
            "AssertionError: expected 42 to be 99",
            "tests/volatileFail.test.ts:13:16",
        ]
    )
    out, _ = build_log_skeleton(log, budget_tokens=1500, capture_path=None)
    assert "previous line repeated 64 more times" in out
    assert out.count("failed to parse rule payload") == 1
    assert "AssertionError: expected 42 to be 99" in out
    assert "tests/volatileFail.test.ts:13:16" in out


def test_log_skeleton_oversized_distinct_cluster_preserves_head_and_tail() -> None:
    log = "\n".join([f"ERROR distinct item {i}" for i in range(200)] + ["AssertionError: final root cause"])
    out, _ = build_log_skeleton(log, budget_tokens=80, capture_path=None)
    assert "lines omitted)" in out
    assert "ERROR distinct item 0" in out
    assert "AssertionError: final root cause" in out


def test_log_skeleton_handles_empty_and_cr_only_logs() -> None:
    assert build_log_skeleton("  \n ", budget_tokens=100, capture_path=None) == ("", [])
    out, _ = build_log_skeleton("ok\rERROR bad\rok", budget_tokens=100, capture_path=None)
    assert "[lines 1-3]" in out  # bare CR counted as a line break, matching the capture file


def _oversized_log() -> tuple[str, CaptureSlice, list[str]]:
    errors = {
        20: "ERROR early head failure",
        2500: "ERROR buried middle failure",
        4990: "ERROR final tail failure",
    }
    text = numbered_log(5000, {k: v for k, v in errors.items()})
    sl = bound_capture_text(text, max_bytes=6000)
    return text, sl, sl.text.split("\n")


def test_oversized_log_labels_map_back_to_capture_lines() -> None:
    text, sl, cap_lines = _oversized_log()
    assert sl.truncated
    out, _ = build_log_skeleton(text, budget_tokens=2000, capture_path="cap/x.log", capture_slice=sl)
    blocks = {b.split("\n")[0]: b for b in out.split("\n\n")}
    head = next(h for h in blocks if "capture lines" in h and "early" in blocks[h])
    s, e = label_range(head)
    assert any("ERROR early head failure" in line for line in cap_lines[s - 1 : e])
    tail = next(h for h in blocks if "capture lines" in h and "final tail" in blocks[h])
    s, e = label_range(tail)
    assert any("ERROR final tail failure" in line for line in cap_lines[s - 1 : e])
    middle = next(h for h in blocks if "buried middle" in blocks[h])
    assert middle.startswith("[orig lines") and "omitted from 500KB capture" in middle


def test_oversized_log_without_capture_file_keeps_plain_labels() -> None:
    text, sl, _ = _oversized_log()
    out, _ = build_log_skeleton(text, budget_tokens=2000, capture_path=None, capture_slice=sl)
    assert "[lines 2500-" in out or re.search(r"\[lines 24\d\d-25\d\d\]", out)
    assert "capture lines" not in out


def test_log_prompt_context_variants() -> None:
    small = "tiny error log"
    assert extract_log_prompt_context(small, input_budget_tokens=100) == (small, [])
    big = numbered_log(3000, {1500: "ERROR needle failure"})
    ctx, notes = extract_log_prompt_context(big, input_budget_tokens=200)
    assert "ERROR needle failure" in ctx and "filler line 5" not in ctx
    assert any("error cluster" in n for n in notes)
    anchorless = "\n".join(f"info {i}" for i in range(3000))
    ctx2, notes2 = extract_log_prompt_context(anchorless, input_budget_tokens=100)
    assert notes2 and "omitted by ai-wrap" in ctx2


def test_log_prompt_context_reports_omitted_earlier_clusters() -> None:
    log = "\n".join(f"ERROR failure {i}\n" + "pad\n" * 30 for i in range(60))
    ctx, notes = extract_log_prompt_context(log, input_budget_tokens=150)
    assert "ERROR failure 59" in ctx
    assert any("omitted" in n for n in notes)


# --------------------------------------------------------------------------- fidelity


def digest(*paths: str) -> DiffSummary:
    return DiffSummary(intent="x", files=[FileDigest(path=p, change="c") for p in paths])


def test_extract_rename_sources_and_error_signatures() -> None:
    patch = DiffFile(
        "new.py", "diff --git a/old.py b/new.py\nsimilarity index 90%\nrename from old.py\nrename to new.py\n"
    )
    assert extract_rename_sources([patch]) == {"old.py"}
    log = (
        "ERROR tests/test_a.py\nFAILED tests/test_a.py::test_x - AssertionError: no\n"
        "app.py:3:1: F401 unused\nerror[E0308]: mismatch\n--- FAIL: TestRoute (0.1s)\npanic: boom\n"
    )
    sigs = extract_error_signatures(log)
    assert {"AssertionError", "F401", "E0308", "TestRoute", "panic"} <= sigs
    assert "tests/test_a.py::test_x" in sigs


def test_diff_fidelity_accepts_grounded_paths_including_separator_and_prefix_variants() -> None:
    valid = {"src/app.py", ".github/workflows/ci.yml", "a/pkg/mod.py"}
    ok, codes = check_diff_fidelity(
        digest("src\\app.py", "./.github/workflows/ci.yml", "b/src/app.py", "a/pkg/mod.py"),
        valid,
        raw_est_tokens=500,
        pre_trim_overlay_tokens=100,
        case_fold=False,
    )
    assert (ok, codes) == ([], [])


def test_diff_fidelity_flags_hallucinated_missing_and_no_reduction() -> None:
    warnings, codes = check_diff_fidelity(
        digest("src/ghost.py"), {"src/app.py"}, raw_est_tokens=100, pre_trim_overlay_tokens=100, case_fold=False
    )
    assert codes == ["hallucinated_path", "no_net_reduction"]
    assert any(w.startswith("hallucinated_path: src/ghost.py") for w in warnings)
    _, codes2 = check_diff_fidelity(digest(), {"src/app.py"}, raw_est_tokens=10, pre_trim_overlay_tokens=1)
    assert codes2 == ["missing_files"]
    # no valid paths at all -> nothing to ground against, an empty files list is not a violation
    assert check_diff_fidelity(digest(), set(), raw_est_tokens=10, pre_trim_overlay_tokens=1) == ([], [])


def test_diff_fidelity_top_level_a_directory_is_not_aliased() -> None:
    _, codes = check_diff_fidelity(
        digest("foo.py"), {"a/foo.py"}, raw_est_tokens=99, pre_trim_overlay_tokens=1, case_fold=False
    )
    assert codes == ["hallucinated_path"]


def test_diff_fidelity_case_folding_is_explicit() -> None:
    folded, _ = check_diff_fidelity(
        digest("SRC/App.py"), {"src/app.py"}, raw_est_tokens=9, pre_trim_overlay_tokens=1, case_fold=True
    )
    exact, codes = check_diff_fidelity(
        digest("SRC/App.py"), {"src/app.py"}, raw_est_tokens=9, pre_trim_overlay_tokens=1, case_fold=False
    )
    assert folded == [] and codes == ["hallucinated_path"] and exact


def log_summary(severity: str = "error", cause: str = "ModuleNotFoundError: x", evidence: str = "") -> LogSummary:
    return LogSummary(severity=severity, root_causes=[Hypothesis(cause=cause, evidence=evidence)])


def test_log_fidelity_signature_retention() -> None:
    sigs = {"ModuleNotFoundError"}
    assert check_log_fidelity(log_summary(), error_signatures=sigs, raw_est_tokens=50, pre_trim_overlay_tokens=5) == (
        [],
        [],
    )
    _, codes = check_log_fidelity(
        log_summary(cause="something unrelated"), error_signatures=sigs, raw_est_tokens=50, pre_trim_overlay_tokens=5
    )
    assert codes == ["missing_error_signature"]
    # signature appearing only in evidence still counts; no signatures -> rule does not apply
    assert check_log_fidelity(
        log_summary(cause="x", evidence="saw modulenotfounderror"),
        error_signatures=sigs,
        raw_est_tokens=50,
        pre_trim_overlay_tokens=5,
    ) == ([], [])
    assert (
        check_log_fidelity(
            log_summary(cause="x"), error_signatures=set(), raw_est_tokens=50, pre_trim_overlay_tokens=5
        )[1]
        == []
    )


@pytest.mark.parametrize("severity", ["info", "OK", " pass ", "none", "success", "unknown", "low", ""])
def test_log_fidelity_exit_code_polarity_rejects_non_failure_labels(severity: str) -> None:
    _, codes = check_log_fidelity(
        log_summary(severity=severity),
        error_signatures=set(),
        exit_code=1,
        raw_est_tokens=50,
        pre_trim_overlay_tokens=5,
    )
    assert codes == ["exit_code_polarity"]


def test_log_fidelity_exit_code_edge_cases() -> None:
    base = {"error_signatures": set(), "raw_est_tokens": 50, "pre_trim_overlay_tokens": 5}
    assert check_log_fidelity(log_summary(severity="info"), exit_code=None, **base)[1] == []  # informational log
    assert check_log_fidelity(log_summary(severity="info"), exit_code=0, **base)[1] == []
    empty = LogSummary(severity="error", root_causes=[])
    assert check_log_fidelity(empty, exit_code=2, **base)[1] == ["missing_root_causes"]
    assert check_log_fidelity(empty, exit_code=None, **base)[1] == []  # empty causes only matter on failures
    _, codes = check_log_fidelity(log_summary(), error_signatures=set(), raw_est_tokens=5, pre_trim_overlay_tokens=5)
    assert codes == ["no_net_reduction"]


# --------------------------------------------------------------------------- budget trimming


def big_log_summary() -> LogSummary:
    return LogSummary(
        severity="error",
        root_causes=[
            Hypothesis(cause="Generic cause", evidence="E" * 400),
            Hypothesis(cause="ModuleNotFoundError root", evidence="S" * 300),
        ],
        fix_options=["fix one " * 10, "fix two " * 10],
    )


def test_budget_notes_empty_when_nothing_trimmed() -> None:
    summary = log_summary()
    trimmed, notes = enforce_budget_with_notes(summary, 10_000)
    assert notes == [] and trimmed == summary


def test_log_budget_never_drops_last_root_cause_and_reports_it() -> None:
    trimmed, notes = enforce_budget_with_notes(big_log_summary(), 40)
    assert isinstance(trimmed, LogSummary) and len(trimmed.root_causes) == 1
    assert trimmed.fix_options == []
    assert notes and "fix option(s)" in notes[0] and "root cause(s)" in notes[0]


def test_log_budget_promotes_signature_bearing_cause() -> None:
    trimmed, _ = enforce_budget_with_notes(big_log_summary(), 70, error_signatures={"ModuleNotFoundError"})
    assert isinstance(trimmed, LogSummary)
    assert trimmed.root_causes[0].cause.startswith("ModuleNotFoundError")


def test_log_budget_protects_signature_in_evidence_when_trimming_text() -> None:
    summary = LogSummary(
        severity="error",
        root_causes=[Hypothesis(cause="C" * 500, evidence="ModuleNotFoundError at line 3")],
    )
    trimmed, notes = enforce_budget_with_notes(summary, 40, error_signatures={"ModuleNotFoundError"})
    assert isinstance(trimmed, LogSummary)
    assert trimmed.root_causes[0].evidence == "ModuleNotFoundError at line 3"
    assert any("truncated cause" in n for n in notes)


def test_diff_budget_drops_risks_then_files_but_keeps_first_file() -> None:
    summary = DiffSummary(
        intent="I" * 300,
        files=[FileDigest(path=f"src/f{i}.py", change="c" * 200) for i in range(6)],
        risks=["r" * 100] * 4,
        test_notes="t" * 300,
    )
    trimmed, notes = enforce_budget_with_notes(summary, 50)
    assert isinstance(trimmed, DiffSummary)
    assert trimmed.files and trimmed.files[0].path == "src/f0.py" and len(trimmed.files) == 1
    assert trimmed.risks == []
    assert notes and "risk(s)" in notes[0] and "file(s)" in notes[0] and "truncated" in notes[0]


def test_enforce_budget_wrapper_returns_only_summary() -> None:
    out = enforce_budget(big_log_summary(), 40)
    assert isinstance(out, LogSummary) and len(out.root_causes) == 1


# --------------------------------------------------------------------------- service: renderers + hybrid


def test_compression_outcome_is_constructible_with_defaults() -> None:
    out = CompressionOutcome()
    assert out.mode == "deterministic" and out.model == "deterministic" and out.attempts == 0
    assert out.summary is None and out.capture_path is None


def test_render_compression_output_dedupes_notes_already_in_skeleton() -> None:
    out = CompressionOutcome(
        skeleton="Notes:\n- already shown",
        notes=["already shown", f"{OFFLINE_NOTE_PREFIX} down; returned deterministic skeleton"],
        fidelity_warnings=["hallucinated_path: x.py"],
        budget_omissions=["budget trimmed: omitted 1 risk(s)"],
    )
    text = render_compression_output(out)
    assert text.count("already shown") == 1
    assert OFFLINE_NOTE_PREFIX in text and "overlay discarded (hallucinated_path: x.py)" in text
    assert "budget trimmed: omitted 1 risk(s)" in text
    text.encode("cp1252")


def test_render_handoff_brief_prefers_overlay_then_compact_then_skeleton() -> None:
    with_overlay = CompressionOutcome(summary=digest("src/a.py"), notes=["n1"], compact_brief="compact")
    assert "src/a.py" in render_handoff_brief(with_overlay)
    assert render_handoff_brief(CompressionOutcome(compact_brief="compact", skeleton="skel")) == "compact"
    assert render_handoff_brief(CompressionOutcome(skeleton="s" * 5000), max_chars=100) == "s" * 100
    assert "Local LLM overlay" in render_compression_output(CompressionOutcome(summary=log_summary()))


class Recorder:
    def __init__(self) -> None:
        self.budgets: list[int] = []

    def __call__(self, budget: int) -> str:
        self.budgets.append(budget)
        return f"SKELETON(budget={budget})"


def make_request(
    builder: Recorder, *, raw: int = 400, deterministic: bool = False, passes: bool = True
) -> HybridRequest:
    def check(_summary: DiffSummary | LogSummary, _raw: int, _overlay: int) -> tuple[list[str], list[str]]:
        return ([], []) if passes else (["hallucinated_path: ghost.py"], ["hallucinated_path"])

    return HybridRequest(
        kind="diff",
        cfg=CompressionConfig(),
        model="llama3.2:latest",
        keep_alive="1m",
        raw_est_tokens=raw,
        input_est_tokens=raw,
        system_prompt="sys",
        user_prompt="usr",
        response_model=DiffSummary,
        skeleton_builder=builder,
        check_fidelity=check,
        notes=["filter note"],
        compact_brief="compact brief",
        capture_path=".ai-context/local/logs/captures/x.log",
        deterministic=deterministic,
    )


def never_called() -> object:
    raise AssertionError("Ollama client must not be created on this path")


def run_rows(root: Path) -> list[sqlite3.Row]:
    with connect(root) as conn:
        return conn.execute("SELECT model, status, error, prompt_tokens FROM compression_runs").fetchall()


@pytest.mark.parametrize("reason", ["forced", "small_input"])
def test_hybrid_skips_ollama_when_deterministic_or_input_is_small(tmp_path: Path, reason: str) -> None:
    init_ctx(tmp_path)
    builder = Recorder()
    req = make_request(builder, raw=400 if reason == "forced" else 249, deterministic=reason == "forced")
    outcome = run_hybrid_overlay(tmp_path, req, client_factory=never_called)  # type: ignore[arg-type]
    assert outcome.mode == "deterministic" and outcome.fidelity_status == "not_applicable"
    assert outcome.summary is None and outcome.attempts == 0 and outcome.model == "deterministic"
    assert builder.budgets == [1200]  # skeleton gets the whole envelope
    assert outcome.net_tokens_saved == max(0, outcome.raw_est_tokens - outcome.emitted_est_tokens)
    rows = run_rows(tmp_path)
    assert len(rows) == 1 and rows[0]["model"] == "deterministic" and rows[0]["status"] == "ok"


def test_hybrid_threshold_boundary_calls_ollama_at_exactly_min_llm_tokens(tmp_path: Path) -> None:
    builder = Recorder()
    client = mock_ollama_client(VALID_DIFF_JSON)
    outcome = run_hybrid_overlay(tmp_path, make_request(builder, raw=250), client=client)
    assert outcome.mode == "hybrid" and outcome.attempts == 1


def test_hybrid_offline_falls_back_without_raising_and_records_ok_run(tmp_path: Path) -> None:
    init_ctx(tmp_path)

    def offline() -> object:
        raise OllamaOfflineError("Ollama is not running")

    outcome = run_hybrid_overlay(tmp_path, make_request(Recorder()), client_factory=offline)  # type: ignore[arg-type]
    assert outcome.mode == "deterministic" and outcome.summary is None and outcome.attempts == 0
    assert any(n.startswith(OFFLINE_NOTE_PREFIX) and "Ollama is not running" in n for n in outcome.notes)
    assert "filter note" in outcome.notes
    rows = run_rows(tmp_path)
    assert rows[0]["status"] == "ok" and "not running" in rows[0]["error"]


def test_hybrid_pass_shares_one_budget_envelope_and_keeps_overlay(tmp_path: Path) -> None:
    init_ctx(tmp_path)
    builder = Recorder()
    outcome = run_hybrid_overlay(tmp_path, make_request(builder), client=mock_ollama_client(VALID_DIFF_JSON))
    assert outcome.mode == "hybrid" and outcome.fidelity_status == "passed"
    assert isinstance(outcome.summary, DiffSummary) and outcome.model == "llama3.2:latest"
    assert builder.budgets == [1200, 660]  # full-budget first, then ~55% once an overlay is attached
    assert outcome.skeleton == "SKELETON(budget=660)"
    assert outcome.stats.prompt_tokens == 100 and outcome.attempts == 1
    assert outcome.capture_path and outcome.compact_brief == "compact brief"
    text = render_compression_output(outcome)
    assert "Add Phase 2 compression" in text and text.startswith("SKELETON(budget=660)")
    rows = run_rows(tmp_path)
    assert rows[0]["model"] == "llama3.2:latest" and rows[0]["prompt_tokens"] == 100


def test_hybrid_fidelity_failure_fails_closed_to_full_budget_skeleton(tmp_path: Path) -> None:
    builder = Recorder()
    outcome = run_hybrid_overlay(
        tmp_path, make_request(builder, passes=False), client=mock_ollama_client(VALID_DIFF_JSON)
    )
    assert outcome.mode == "deterministic_fallback" and outcome.fidelity_status == "failed"
    assert outcome.summary is None and outcome.fidelity_rule_codes == ["hallucinated_path"]
    assert builder.budgets == [1200] and outcome.skeleton == "SKELETON(budget=1200)"
    assert outcome.attempts == 1 and outcome.model == "llama3.2:latest"  # the model really ran
    assert "overlay discarded (hallucinated_path: ghost.py)" in render_compression_output(outcome)


def test_hybrid_log_overlay_with_real_fidelity_checks(tmp_path: Path) -> None:
    def check(summary: DiffSummary | LogSummary, raw: int, overlay: int) -> tuple[list[str], list[str]]:
        assert isinstance(summary, LogSummary)
        return check_log_fidelity(
            summary,
            error_signatures={"ModuleNotFoundError"},
            exit_code=1,
            raw_est_tokens=raw,
            pre_trim_overlay_tokens=overlay,
        )

    req = make_request(Recorder(), raw=2000)
    req.kind, req.response_model, req.check_fidelity = "log", LogSummary, check
    outcome = run_hybrid_overlay(tmp_path, req, client=mock_ollama_client(VALID_LOG_JSON))
    assert outcome.mode == "hybrid" and isinstance(outcome.summary, LogSummary)


def test_hybrid_never_writes_into_uninitialized_repo(tmp_path: Path) -> None:
    run_hybrid_overlay(tmp_path, make_request(Recorder(), deterministic=True))
    assert not (tmp_path / ".ai-context").exists()


def test_hybrid_merges_tuple_skeleton_notes_without_dropping_offline_note(tmp_path: Path) -> None:
    def builder(budget: int) -> tuple[str, list[str]]:
        return f"SKEL({budget})", ([f"skeleton truncated at {budget}"] if budget < 1200 else [])

    req = make_request(Recorder(), raw=400)
    req.skeleton_builder = builder
    outcome = run_hybrid_overlay(tmp_path, req, client=mock_ollama_client(VALID_DIFF_JSON))
    assert outcome.skeleton == "SKEL(660)"
    assert "skeleton truncated at 660" in outcome.notes and "filter note" in outcome.notes

    def offline() -> object:
        raise OllamaOfflineError("down")

    req2 = make_request(Recorder(), raw=400)
    req2.skeleton_builder = lambda budget: ("SKEL", ["full-budget note"])
    out2 = run_hybrid_overlay(tmp_path, req2, client_factory=offline)  # type: ignore[arg-type]
    assert "full-budget note" in out2.notes and any(n.startswith(OFFLINE_NOTE_PREFIX) for n in out2.notes)


# --------------------------------------------------------------------------- Stage 1 coverage closers


def test_capture_entries_tolerate_iterdir_and_stat_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cap_dir = tmp_path / "caps"
    cap_dir.mkdir()
    (cap_dir / "a.log").write_text("x", encoding="utf-8")
    real_stat = Path.stat

    def flaky_stat(self: Path, *args: object, **kwargs: object) -> os.stat_result:
        if self.name == "a.log":
            raise OSError("locked")
        return real_stat(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "stat", flaky_stat)
    assert captures._capture_entries(cap_dir) == []
    monkeypatch.undo()

    def boom(self: Path) -> object:
        raise OSError("denied")

    monkeypatch.setattr(Path, "iterdir", boom)
    assert captures._capture_entries(cap_dir) == []


def test_error_signatures_skip_non_failure_lines_and_dedupe_hallucinated_paths() -> None:
    sigs = extract_error_signatures("all good here\nTraceback (most recent call last):\nValueError: bad\n")
    assert "ValueError" in sigs

    summary = DiffSummary(
        intent="x",
        files=[FileDigest(path="ghost1.py", change="c"), FileDigest(path="ghost2.py", change="c")],
        risks=[],
        test_notes="",
    )
    warnings, codes = check_diff_fidelity(summary, ["real.py"], raw_est_tokens=1000, pre_trim_overlay_tokens=10)
    assert codes == ["hallucinated_path"] and len(warnings) == 2


def test_log_skeleton_head_tail_with_giant_first_or_last_line() -> None:
    giant_first = "H" * 900 + "\n" + "\n".join(f"row {i}" for i in range(30))
    skel, notes = build_log_skeleton(giant_first, budget_tokens=100, capture_path=None)
    assert "emitted head/tail slices" in notes[0] and "row 29" in skel and "H" * 50 not in skel

    giant_last = "\n".join(f"row {i}" for i in range(60)) + "\n" + "T" * 900
    skel2, notes2 = build_log_skeleton(giant_last, budget_tokens=100, capture_path=None)
    assert "emitted head/tail slices" in notes2[0] and "row 0" in skel2 and "T" * 50 not in skel2


def test_diff_file_summary_flags_files_whose_patch_was_omitted_for_budget() -> None:
    from aiorch.compress.skeleton import diff_file_summary

    kept = [
        DiffFile(path="src/a.py", patch="--- a/src/a.py\n+++ b/src/a.py\n@@ -1 +1,2 @@\n-old\n+new\n+more\n"),
        DiffFile(path="src/b.py", patch="@@ -1 +1 @@\n-x\n+y\n"),
    ]
    assert diff_file_summary(kept, {"src/a.py", "src/b.py"}) == "- src/a.py (+2/-1)\n- src/b.py (+1/-1)"
    partial = diff_file_summary(kept, ["src/a.py"])
    assert partial.splitlines() == ["- src/a.py (+2/-1)", "- src/b.py (+1/-1) (stat only; patch omitted for budget)"]
    assert diff_file_summary([], set()) == ""


@pytest.mark.parametrize(
    "line",
    [
        "E       assert 1 == 2",
        "ValidationError: 1 validation error for Config",
        "error: could not compile `demo` (lib) due to 2 previous errors",
        "test core::parse ... FAILED",
        "thread 'main' panicked at src/main.rs:12:5",
        "ReferenceError: foo is not defined",
        "ERR_PNPM_NO_MATCHING_VERSION  No matching version found for pkg@^9.0.0",
        "FAIL  src/app.test.ts",
        "FAIL\tgithub.com/org/pkg [build failed]",
        "::error file=src/app.py,line=12::boom",
        "Process completed with exit code 1",
        "fatal: not a git repository (or any of the parent directories): .git",
        "FATAL database down",
    ],
)
def test_log_skeleton_multi_ecosystem_anchors(line: str) -> None:
    log = numbered_log(40, {20: line})
    out, notes = build_log_skeleton(log, budget_tokens=500, capture_path=None)
    assert line in out
    assert not any("no failure anchors" in n for n in notes)


@pytest.mark.parametrize(
    "line",
    [
        "ERROR_COUNT = 0",
        "Found 0 errors",
        "Process completed with exit code 0",
        "test_error_handling PASSED",
        "test_ValueError PASSED",
    ],
)
def test_log_skeleton_ignores_benign_zero_and_passing_lines(line: str) -> None:
    log = numbered_log(40, {20: line})
    _, notes = build_log_skeleton(log, budget_tokens=2000, capture_path=None)
    assert any("no failure anchors" in n for n in notes)


def test_extract_error_signatures_filters_false_positive_codes_and_captures_ecosystems() -> None:
    log = "\n".join(
        [
            "ERROR SHA256 PY312 PEP561 ES2022 mismatch",
            "test_ValueError PASSED",
            "test core::parse ... FAILED",
            "thread 'main' panicked at src/main.rs:12:5",
            "ERR_PNPM_NO_MATCHING_VERSION bad lock",
            "ReferenceError: foo is not defined",
            "ValidationError: invalid config",
            "error[E0308]: mismatched types",
            "src/a.ts(3,1): error TS2345: bad arg",
            "app.py:12:1: F401 unused import",
        ]
    )
    sigs = extract_error_signatures(log)
    for ignored in ("SHA256", "PY312", "PEP561", "ES2022", "test_ValueError"):
        assert ignored not in sigs
    assert {
        "core::parse",
        "panic",
        "ERR_PNPM_NO_MATCHING_VERSION",
        "ReferenceError",
        "ValidationError",
        "E0308",
        "TS2345",
        "F401",
    } <= sigs


def test_multi_ecosystem_fidelity_gate_rust_and_vitest_logs() -> None:
    rust_log = numbered_log(
        60,
        {
            45: "error[E0308]: mismatched types",
            46: "test core::parse ... FAILED",
            47: "thread 'main' panicked at src/main.rs:12:5",
        },
    )
    rust_skel, _ = build_log_skeleton(rust_log, budget_tokens=400, capture_path=None)
    assert "core::parse" in rust_skel and "panicked at" in rust_skel
    rust_sigs = extract_error_signatures(rust_log)
    assert {"E0308", "core::parse", "panic"} <= rust_sigs
    assert check_log_fidelity(
        log_summary(cause="core::parse failed with E0308", evidence="panicked at src/main.rs:12:5"),
        error_signatures=rust_sigs,
        exit_code=101,
        raw_est_tokens=400,
        pre_trim_overlay_tokens=40,
    ) == ([], [])
    _, bad_rust = check_log_fidelity(
        log_summary(cause="Build issue", evidence="something went wrong"),
        error_signatures=rust_sigs,
        exit_code=101,
        raw_est_tokens=400,
        pre_trim_overlay_tokens=40,
    )
    assert bad_rust == ["missing_error_signature"]

    vitest_log = numbered_log(
        60,
        {
            40: "FAIL  src/app.test.ts",
            41: "ReferenceError: foo is not defined",
            42: "ERR_PNPM_NO_MATCHING_VERSION missing",
        },
    )
    vitest_skel, _ = build_log_skeleton(vitest_log, budget_tokens=400, capture_path=None)
    assert "ReferenceError" in vitest_skel and "src/app.test.ts" in vitest_skel
    vitest_sigs = extract_error_signatures(vitest_log)
    assert {"src/app.test.ts", "ReferenceError", "ERR_PNPM_NO_MATCHING_VERSION"} <= vitest_sigs
    assert check_log_fidelity(
        log_summary(cause="ReferenceError in src/app.test.ts", evidence="foo is not defined"),
        error_signatures=vitest_sigs,
        exit_code=1,
        raw_est_tokens=400,
        pre_trim_overlay_tokens=40,
    ) == ([], [])


def _worker_timeout_block(idx: int) -> str:
    uuid = f"550e8400-e29b-41d4-a716-4466554400{idx:02d}"
    ptr = f"0x7f9a1c{idx - 1:02x}"
    ts = f"2026-12-12T01:00:{idx:02d}Z"
    dur = f"{12 + (idx - 1) * 13}ms"
    return (
        f"{ts} FAILED tests/test_worker.py:42\nTimeoutError: request req={uuid} timed out after {dur} at object {ptr}"
    )


def test_log_skeleton_template_folds_volatile_tokens_while_preserving_verbatim_exemplar() -> None:
    spacer = "\n" + "ok\n" * 10
    log3 = "ok\nok\n" + spacer.join(_worker_timeout_block(i) for i in range(1, 4)) + spacer
    out, _ = build_log_skeleton(log3, budget_tokens=1000, capture_path=None)
    assert "550e8400-e29b-41d4-a716-446655440001" in out
    assert "550e8400-e29b-41d4-a716-446655440002" not in out
    assert "repeated 3 times" in out
    assert "; also at " in out
    assert out.count("TimeoutError:") == 1
    out.encode("cp1252")

    log14 = "ok\nok\n" + spacer.join(_worker_timeout_block(i) for i in range(1, 15)) + spacer
    out14, _ = build_log_skeleton(log14, budget_tokens=1000, capture_path=None)
    header14 = out14.splitlines()[0]
    assert "repeated 14 times" in header14
    assert header14.count("[lines ") == 11  # first exemplar + at most 10 extra coordinates
    assert "; +3 more" in header14
    assert out14.count("TimeoutError:") == 1


def test_log_skeleton_template_folding_never_merges_distinct_lines_or_errors() -> None:
    spacer = "\n" + "ok\n" * 10
    log = spacer.join(
        [
            "src/a.py:12: ValueError: bad id",
            "src/a.py:88: ValueError: bad id",
            "src/a.py:12: KeyError: 'x'",
        ]
    )
    out, _ = build_log_skeleton(log, budget_tokens=1000, capture_path=None)
    assert "repeated" not in out
    assert ":12" in out and ":88" in out
    assert "KeyError" in out
    assert out.count("ValueError: bad id") == 2
