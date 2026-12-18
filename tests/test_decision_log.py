"""Decision log integrity: same-ID entries, one lock for readers and writers, multi-line fields, strict UTF-8."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

import aiorch.mcp.tools
import aiorch.state.archive
from aiorch.cli import app
from aiorch.mcp.tools import _record_decision
from aiorch.state.archive import (
    ARCHIVE_DIR,
    COMPLETED_STEPS_ARCHIVE_FILE,
    DECISIONS_ARCHIVE_FILE,
    archive_completed_steps,
    archive_decisions,
    next_decision_id,
)
from aiorch.state.schema import CompletedStep
from aiorch.state.store import DECISIONS_FILE, StateError, context_dir, init_context, load_state, save_state
from tests.conftest import run_git
from tests.interleave import finish, run_writer_during

runner = CliRunner()

_HEADING = re.compile(r"^## D-(\d{4})\b", re.MULTILINE)
SAME_ID_MESSAGE = (
    "Different decision entries share the ID {D-0001, D-0002}; nothing was changed. "
    "Run `ai-wrap context archive --renumber` to give the later copies new IDs, or fix the IDs by hand."
)


def _init(repo: Path) -> None:
    assert runner.invoke(app, ["init", "--path", str(repo)]).exit_code == 0
    run_git(repo, "add", ".")
    run_git(repo, "commit", "-m", "chore: add context")


def _block(number: int, title: str, body: str) -> str:
    return (
        f"## D-{number:04d} — {title}\n\n- Date: 2026-12-12\n- Status: accepted\n- Decision: {body}\n"
        "- Rationale: Keep it simple.\n"
    )


def _write_active(repo: Path, blocks: list[str], preamble: str = "# Decisions — demo\n") -> Path:
    path = context_dir(repo) / DECISIONS_FILE
    path.write_bytes((preamble + "\n" + "\n".join(blocks)).encode("utf-8"))
    return path


def _write_archive(repo: Path, blocks: list[str]) -> Path:
    path = context_dir(repo) / ARCHIVE_DIR / DECISIONS_ARCHIVE_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(("# Archived Decisions — demo\n\n" + "\n".join(blocks)).encode("utf-8"))
    return path


def _both(repo: Path) -> str:
    ctx = context_dir(repo)
    archive = ctx / ARCHIVE_DIR / DECISIONS_ARCHIVE_FILE
    text = (ctx / DECISIONS_FILE).read_text(encoding="utf-8")
    return text + (archive.read_text(encoding="utf-8") if archive.is_file() else "")


def _ids(text: str) -> list[int]:
    return [int(m.group(1)) for m in _HEADING.finditer(text)]


def _same_id_fixture(repo: Path) -> tuple[Path, Path]:
    active = _write_active(
        repo,
        [
            _block(1, "First", "BODY_ONE"),
            _block(2, "Database", "USE_POSTGRES"),
            _block(2, "Cache", "USE_REDIS"),
            _block(3, "Third", "BODY_THREE"),
        ],
    )
    archive = _write_archive(repo, [_block(1, "Old", "OLD_ARCHIVED"), _block(9, "Nine", "ARCHIVED_NINE")])
    return active, archive


def test_archive_stops_when_different_entries_share_an_id(git_repo: Path) -> None:
    _init(git_repo)
    active, archive = _same_id_fixture(git_repo)
    before = (active.read_bytes(), archive.read_bytes())

    with pytest.raises(StateError) as err:
        archive_decisions(git_repo, keep=1)
    message = str(err.value)
    assert "D-0001" in message and "D-0002" in message and "--renumber" in message
    assert (active.read_bytes(), archive.read_bytes()) == before

    result = runner.invoke(
        app, ["context", "archive", "--path", str(git_repo), "--decisions-only", "--keep-decisions", "1"]
    )
    assert result.exit_code == 1
    assert " ".join(result.output.split()) == SAME_ID_MESSAGE
    assert (active.read_bytes(), archive.read_bytes()) == before


def test_archive_dry_run_also_refuses_repeated_ids(git_repo: Path) -> None:
    _init(git_repo)
    active, archive = _same_id_fixture(git_repo)
    before = (active.read_bytes(), archive.read_bytes())
    with pytest.raises(StateError, match="--renumber"):
        archive_decisions(git_repo, keep=1, dry_run=True)
    assert (active.read_bytes(), archive.read_bytes()) == before


def test_archive_renumber_keeps_every_entry(git_repo: Path) -> None:
    _init(git_repo)
    _same_id_fixture(git_repo)

    report = archive_decisions(git_repo, keep=1, renumber=True)

    text = _both(git_repo)
    for marker in ("BODY_ONE", "USE_POSTGRES", "USE_REDIS", "BODY_THREE", "OLD_ARCHIVED", "ARCHIVED_NINE"):
        assert text.count(marker) == 1, marker
    ids = _ids(text)
    assert len(ids) == len(set(ids)) == 6
    assert sorted(ids) == [1, 2, 3, 9, 10, 11]
    assert report["renumbered"] == ["D-0001 → D-0010", "D-0002 → D-0011"]
    assert "- Note: renumbered from D-0001 (another entry had the same ID)" in text
    assert "- Note: renumbered from D-0002 (another entry had the same ID)" in text
    assert report["archived_count"] == 3
    assert report["archived_ids"] == ["D-0010", "D-0002", "D-0011"]
    assert next_decision_id(context_dir(git_repo)) == 12


def test_archive_renumber_avoids_ids_of_entries_that_stay(git_repo: Path) -> None:
    _init(git_repo)
    _write_active(
        git_repo,
        [
            _block(1, "First", "BODY_ONE"),
            _block(2, "Database", "USE_POSTGRES"),
            _block(2, "Cache", "USE_REDIS"),
            _block(20, "Kept", "KEPT_BODY"),
        ],
    )
    _write_archive(git_repo, [_block(1, "Old", "OLD_ARCHIVED")])

    report = archive_decisions(git_repo, keep=1, renumber=True)

    assert report["renumbered"] == ["D-0001 → D-0021", "D-0002 → D-0022"]
    assert sorted(_ids(_both(git_repo))) == [1, 2, 20, 21, 22]


def test_archive_renumber_dry_run_lists_the_plan_and_writes_nothing(git_repo: Path) -> None:
    _init(git_repo)
    active, archive = _same_id_fixture(git_repo)
    before = (active.read_bytes(), archive.read_bytes())

    result = runner.invoke(
        app,
        ["context", "archive", "--path", str(git_repo), "--decisions-only", "--keep-decisions", "1", "--renumber"]
        + ["--dry-run"],
    )

    assert result.exit_code == 0, result.output
    assert "D-0001 → D-0010" in result.output
    assert (active.read_bytes(), archive.read_bytes()) == before


def test_archive_renumber_cli_prints_the_renumbered_ids(git_repo: Path) -> None:
    _init(git_repo)
    _same_id_fixture(git_repo)
    result = runner.invoke(
        app,
        ["context", "archive", "--path", str(git_repo), "--decisions-only", "--keep-decisions", "1", "--renumber"],
    )
    assert result.exit_code == 0, result.output
    assert "Renumbered: D-0001 → D-0010, D-0002 → D-0011" in result.output


def test_archive_merges_identical_copies(git_repo: Path) -> None:
    _init(git_repo)
    twin = _block(4, "Twin", "TWIN_BODY")
    _write_active(
        git_repo,
        [
            _block(1, "First", "BODY_ONE"),
            _block(3, "Pair", "PAIR_BODY"),
            _block(3, "Pair", "PAIR_BODY").replace("PAIR_BODY\n", "PAIR_BODY  \n"),
            twin,
            _block(5, "Last", "BODY_LAST"),
        ],
    )
    _write_archive(git_repo, [twin])

    report = archive_decisions(git_repo, keep=1)

    text = _both(git_repo)
    for marker in ("BODY_ONE", "PAIR_BODY", "TWIN_BODY", "BODY_LAST"):
        assert text.count(marker) == 1, marker
    assert report["duplicates_merged"] == 2
    assert report["archived_count"] == 4
    assert report["renumbered"] == []
    assert report["kept_count"] == 1
    assert sorted(_ids(text)) == [1, 3, 4, 5]
    archive_text = (context_dir(git_repo) / ARCHIVE_DIR / DECISIONS_ARCHIVE_FILE).read_text(encoding="utf-8")
    assert _ids(archive_text) == [1, 3, 4]


def test_archive_interrupted_between_files_loses_nothing(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _init(git_repo)
    blocks = [_block(i, f"Choice {i}", f"BODY_{i}") for i in range(1, 6)]
    _write_active(git_repo, blocks)
    real_write = aiorch.state.archive.atomic_write_text

    def failing_write(path: Path, text: str, *args: object, **kwargs: object) -> None:
        if Path(path).name == DECISIONS_FILE:
            raise OSError("disk full")
        real_write(path, text, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(aiorch.state.archive, "atomic_write_text", failing_write)
        with pytest.raises(OSError, match="disk full"):
            archive_decisions(git_repo, keep=2)

    ctx = context_dir(git_repo)
    interrupted = (ctx / DECISIONS_FILE).read_text(encoding="utf-8") + (
        ctx / ARCHIVE_DIR / DECISIONS_ARCHIVE_FILE
    ).read_text(encoding="utf-8")
    for i in range(1, 6):
        assert f"BODY_{i}" in interrupted

    archive_decisions(git_repo, keep=2)

    text = _both(git_repo)
    for i in range(1, 6):
        assert text.count(f"BODY_{i}") == 1, i


def test_record_decision_waits_for_running_archive(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _init(git_repo)
    _write_active(git_repo, [_block(i, f"Choice {i}", f"BODY_{i}") for i in range(1, 13)])

    second = run_writer_during(
        monkeypatch,
        lambda: _record_decision(git_repo, {"title": "Late", "decision": "LATE_DECISION"}),
        [(aiorch.state.archive, "_render_active_decisions")],
    )
    archive_decisions(git_repo, keep=8)
    finish(second)

    text = _both(git_repo)
    assert text.count("LATE_DECISION") == 1
    assert sorted(_ids(text)) == list(range(1, 14))


class _NoLock:
    """A lock that never waits, as in a second MCP server process."""

    def __enter__(self) -> None:
        return None

    def __exit__(self, *exc: object) -> None:
        return None


def test_parallel_record_decisions_get_distinct_ids(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _init(git_repo)
    _write_active(git_repo, [_block(1, "First", "BODY_ONE")])
    monkeypatch.setattr(aiorch.mcp.tools, "_DECISION_LOCK", _NoLock())

    second = run_writer_during(
        monkeypatch,
        lambda: _record_decision(git_repo, {"title": "Second", "decision": "SECOND_DECISION"}),
        [(aiorch.mcp.tools, "next_decision_id"), (aiorch.state.archive, "next_decision_id")],
    )
    _record_decision(git_repo, {"title": "First writer", "decision": "FIRST_WRITER_DECISION"})
    finish(second)

    text = (context_dir(git_repo) / DECISIONS_FILE).read_text(encoding="utf-8")
    assert "FIRST_WRITER_DECISION" in text and "SECOND_DECISION" in text
    ids = _ids(text)
    assert len(ids) == len(set(ids)) == 3


def test_record_decision_heading_lines_stay_in_entry(git_repo: Path) -> None:
    _init(git_repo)
    _write_active(git_repo, [])
    _record_decision(
        git_repo,
        {"title": "Ship it", "decision": "Ship it\n## Rollout steps\n1. canary", "rationale": "RATIONALE_X"},
    )

    archive_decisions(git_repo, keep=0)

    ctx = context_dir(git_repo)
    active = (ctx / DECISIONS_FILE).read_text(encoding="utf-8")
    archived = (ctx / ARCHIVE_DIR / DECISIONS_ARCHIVE_FILE).read_text(encoding="utf-8")
    for text in ("Rollout steps", "1. canary", "RATIONALE_X"):
        assert text in archived
        assert text not in active


def test_record_decision_unclosed_fence_stays_in_entry(git_repo: Path) -> None:
    _init(git_repo)
    _write_active(git_repo, [])
    _record_decision(git_repo, {"title": "Fence", "decision": "see\n```\nunfinished", "rationale": "RATIONALE_FIRST"})
    _record_decision(git_repo, {"title": "After", "decision": "AFTER_DECISION", "rationale": "RATIONALE_SECOND"})

    archive_decisions(git_repo, keep=0)

    active = (context_dir(git_repo) / DECISIONS_FILE).read_text(encoding="utf-8")
    assert "- **D-0001** — Fence" in active and "- **D-0002** — After" in active
    archived = (context_dir(git_repo) / ARCHIVE_DIR / DECISIONS_ARCHIVE_FILE).read_text(encoding="utf-8")
    assert _ids(archived) == [1, 2]
    first, second = archived.split("## D-0002")
    assert "RATIONALE_FIRST" in first and "RATIONALE_SECOND" not in first
    assert "RATIONALE_SECOND" in second and "AFTER_DECISION" in second


def test_record_decision_keeps_single_line_fields_unchanged(git_repo: Path) -> None:
    _init(git_repo)
    _write_active(git_repo, [])
    result = _record_decision(
        git_repo, {"title": "Plain", "decision": "One line", "rationale": "Because", "consequences": "None"}
    )
    assert '"recorded": "D-0001"' in result
    text = (context_dir(git_repo) / DECISIONS_FILE).read_text(encoding="utf-8")
    assert "- Decision: One line\n- Rationale: Because\n- Consequences: None\n" in text


BAD_BYTES = b"caf\xe9 \x93q\x94"


def _seed_steps(repo: Path, count: int) -> None:
    state = load_state(repo)
    state.completed_steps = [CompletedStep(description=f"step {i}") for i in range(count)]
    save_state(repo, state)


def _prepare_bad_file(repo: Path, which: str) -> Path:
    ctx = context_dir(repo)
    blocks = [_block(i, f"Choice {i}", f"BODY_{i}") for i in range(1, 4)]
    if which == "decisions":
        path = ctx / DECISIONS_FILE
        path.write_bytes(b"# Decisions\n\n" + BAD_BYTES + b"\n\n" + "\n".join(blocks).encode("utf-8"))
    elif which == "decisions_archive":
        _write_active(repo, blocks)
        path = ctx / ARCHIVE_DIR / DECISIONS_ARCHIVE_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"# Archived\n\n" + BAD_BYTES + b"\n")
    elif which == "completed_steps_archive":
        _seed_steps(repo, 3)
        path = ctx / ARCHIVE_DIR / COMPLETED_STEPS_ARCHIVE_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"# Archived\n\n" + BAD_BYTES + b"\n- [x] old step\n")
    elif which == "record_decision_archive":
        _write_active(repo, blocks)
        path = ctx / ARCHIVE_DIR / DECISIONS_ARCHIVE_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"# Archived\n\n" + BAD_BYTES + b"\n")
    else:
        path = ctx / DECISIONS_FILE
        path.write_bytes(b"# Decisions\n\n" + BAD_BYTES + b"\n")
    return path


def _run_operation(repo: Path, which: str) -> None:
    if which in ("decisions", "decisions_archive"):
        archive_decisions(repo, keep=1)
    elif which == "completed_steps_archive":
        archive_completed_steps(repo, keep=1)
    else:
        _record_decision(repo, {"title": "New", "decision": "NEW_DECISION"})


@pytest.mark.parametrize(
    "which", ["decisions", "decisions_archive", "completed_steps_archive", "record_decision", "record_decision_archive"]
)
def test_non_utf8_context_files_are_left_unchanged(git_repo: Path, which: str) -> None:
    _init(git_repo)
    path = _prepare_bad_file(git_repo, which)
    before = path.read_bytes()

    with pytest.raises(StateError) as err:
        _run_operation(git_repo, which)

    message = str(err.value)
    assert "\n" not in message
    assert path.name in message and "UTF-8" in message
    assert path.read_bytes() == before
    assert "\ufffd".encode() not in (context_dir(git_repo) / DECISIONS_FILE).read_bytes()


@pytest.mark.parametrize(
    "extra", [["--decisions-only", "--keep-decisions", "1"], ["--steps-only", "--keep-steps", "1"]]
)
def test_non_utf8_context_files_make_the_command_exit_one(git_repo: Path, extra: list[str]) -> None:
    _init(git_repo)
    which = "decisions_archive" if "--decisions-only" in extra else "completed_steps_archive"
    path = _prepare_bad_file(git_repo, which)
    before = path.read_bytes()

    result = runner.invoke(app, ["context", "archive", "--path", str(git_repo), *extra])

    assert result.exit_code == 1
    flat = " ".join(result.output.split())
    assert path.name in flat and "is not valid UTF-8" in flat and "left it unchanged" in flat
    assert path.read_bytes() == before


def test_utf8_byte_order_mark_is_kept(git_repo: Path) -> None:
    _init(git_repo)
    ctx = context_dir(git_repo)
    blocks = [_block(i, f"Choice {i}", f"BODY_{i}") for i in range(1, 4)]
    (ctx / DECISIONS_FILE).write_bytes(b"\xef\xbb\xbf# Decisions\n\n" + "\n".join(blocks).encode("utf-8"))

    archive_decisions(git_repo, keep=1)

    assert (ctx / DECISIONS_FILE).read_bytes().startswith(b"\xef\xbb\xbf# Decisions")


def test_archive_header_uses_project_name(tmp_path: Path) -> None:
    repo = tmp_path / "checkout-dir"
    repo.mkdir()
    init_context(repo, name="demo-project")
    _write_active(repo, [_block(i, f"Choice {i}", f"BODY_{i}") for i in range(1, 4)])

    archive_decisions(repo, keep=1)

    header = (context_dir(repo) / ARCHIVE_DIR / DECISIONS_ARCHIVE_FILE).read_text(encoding="utf-8").splitlines()[0]
    assert header == "# Archived Decisions — demo-project"


def test_archive_report_counts_and_header_note(git_repo: Path) -> None:
    _init(git_repo)
    _write_active(git_repo, [_block(i, f"Choice {i}", f"BODY_{i}") for i in range(1, 6)])

    report = archive_decisions(git_repo, keep=2)

    assert report["archived_count"] == 3
    assert report["kept_count"] == 2
    assert report["archived_ids"] == ["D-0001", "D-0002", "D-0003"]
    assert report["duplicates_merged"] == 0
    assert report["renumbered"] == []
    archive_text = (context_dir(git_repo) / ARCHIVE_DIR / DECISIONS_ARCHIVE_FILE).read_text(encoding="utf-8")
    assert "> New decision IDs continue after the highest ID in both files;" in archive_text
    assert "`ai-wrap context archive --renumber` fixes IDs repeated by merged branches." in archive_text


def test_archive_with_nothing_to_move_does_not_check_for_repeated_ids(git_repo: Path) -> None:
    _init(git_repo)
    _write_active(git_repo, [_block(2, "Database", "USE_POSTGRES"), _block(2, "Cache", "USE_REDIS")])
    report = archive_decisions(git_repo, keep=8)
    assert report["archived_count"] == 0


def test_get_decisions_description_names_the_archive_command(git_repo: Path) -> None:
    description = aiorch.mcp.tools.build_server(git_repo).tools["get_decisions"].description
    assert "append-only" not in description
    assert "`ai-wrap context archive` moves old entries to .ai-context/archive/" in description


def test_decision_files_with_windows_line_endings_are_read_as_text(git_repo: Path) -> None:
    _init(git_repo)
    ctx = context_dir(git_repo)
    path = ctx / DECISIONS_FILE
    blocks = [_block(i, f"Choice {i}", f"BODY_{i}") for i in range(1, 4)]
    path.write_bytes(("# Decisions\n\n" + "\n".join(blocks)).replace("\n", "\r\n").encode("utf-8"))

    _record_decision(git_repo, {"title": "Fourth", "decision": "BODY_4"})
    assert b"\r" not in path.read_bytes()

    archive_decisions(git_repo, keep=1)
    raw = path.read_bytes() + (ctx / ARCHIVE_DIR / DECISIONS_ARCHIVE_FILE).read_bytes()
    assert b"\r" not in raw
    assert sorted(_ids(raw.decode("utf-8"))) == [1, 2, 3, 4]
