from __future__ import annotations

from aiorch.compress.filtering import (
    estimate_tokens,
    filter_and_truncate,
    split_diff,
)
from aiorch.compress.log_compressor import truncate_log


def patch_for(path: str, body_lines: int = 5) -> str:
    header = (
        f"diff --git a/{path} b/{path}\nindex 1111111..2222222 100644\n"
        f"--- a/{path}\n+++ b/{path}\n@@ -1,3 +1,3 @@\n"
    )
    return header + "\n".join(f"+line {i} of {path}" for i in range(body_lines)) + "\n"


def test_split_diff_paths() -> None:
    files = split_diff(patch_for("src/a.py") + patch_for("web/b.ts", 3))
    assert [f.path for f in files] == ["src/a.py", "web/b.ts"]


def test_noise_exclusions() -> None:
    binary = "diff --git a/x.bin b/x.bin\nindex 111..222 100644\nBinary files a/x.bin and b/x.bin differ\n"
    raw = (
        patch_for("src/app.py")
        + patch_for("uv.lock")
        + patch_for("package-lock.json")
        + patch_for(".ai-context/HANDOFF.md")
        + patch_for("web/app.min.js")
        + binary
    )
    result = filter_and_truncate(split_diff(raw))
    assert result.kept_paths == ["src/app.py"]
    assert "uv.lock" not in result.text
    joined_notes = " ".join(result.notes)
    for fragment in ("lockfile", "ai-wrap state", "minified asset", "binary file"):
        assert fragment in joined_notes


def test_filtering_is_deterministic() -> None:
    files = split_diff(patch_for("b.py", 50) + patch_for("a.py", 50))
    first = filter_and_truncate(files, input_budget_tokens=300)
    second = filter_and_truncate(split_diff(patch_for("b.py", 50) + patch_for("a.py", 50)), input_budget_tokens=300)
    assert first.text == second.text
    assert first.notes == second.notes


def test_budget_is_enforced_with_notes() -> None:
    files = split_diff("".join(patch_for(f"src/file{i}.py", 200) for i in range(6)))
    result = filter_and_truncate(files, input_budget_tokens=400)
    assert result.input_est_tokens <= 400
    assert result.notes  # truncation/omission must be explained
    assert "truncated by ai-wrap" in result.text or any("omitted" in n for n in result.notes)


def test_max_files_cap() -> None:
    files = split_diff("".join(patch_for(f"src/{name}.py") for name in ("a", "b", "c")))
    result = filter_and_truncate(files, max_files=2)
    assert len(result.kept_paths) == 2
    assert any("max_files" in n for n in result.notes)


def test_all_noise_yields_empty_text() -> None:
    result = filter_and_truncate(split_diff(patch_for("uv.lock") + patch_for("yarn.lock")))
    assert result.text.strip() == ""


def test_source_mentioning_binary_marker_is_not_binary() -> None:
    """Regression: code containing the literal 'Binary files' phrase is NOT binary."""
    patch = patch_for("src/filtering.py") + '+marker = "Binary files a/x.bin and b/x.bin differ"\n'
    result = filter_and_truncate(split_diff(patch))
    assert result.kept_paths == ["src/filtering.py"]
    assert not any("binary file" in n for n in result.notes)


def test_log_truncation_keeps_head_and_tail() -> None:
    text = "START\n" + ("filler line\n" * 5000) + "END-STACK-TRACE\n"
    truncated, notes = truncate_log(text, budget_tokens=100)
    assert truncated.startswith("START")
    assert truncated.rstrip().endswith("END-STACK-TRACE")
    assert estimate_tokens(truncated) <= 125  # budget + explicit omission-marker overhead
    assert notes and "omitted" in notes[0]


def test_short_log_untouched() -> None:
    assert truncate_log("tiny log", 100) == ("tiny log", [])
