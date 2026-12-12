from __future__ import annotations

import json
import subprocess
from pathlib import Path

from typer.testing import CliRunner

from aiorch.cli import app
from aiorch.mcp.tools import build_server
from aiorch.state.archive import (
    ARCHIVE_DIR,
    ARCHIVED_INDEX_MARKER,
    COMPLETED_STEPS_ARCHIVE_FILE,
    DECISIONS_ARCHIVE_FILE,
    archive_completed_steps,
    archive_decisions,
)
from aiorch.state.schema import CompletedStep
from aiorch.state.store import (
    DECISIONS_FILE,
    context_dir,
    init_context,
    load_state,
    refresh_git_facts,
    save_state,
    validate_context,
)


def _seed_decisions(repo: Path, count: int, *, include_custom_notes: bool = True) -> None:
    ctx = context_dir(repo)
    parts = [
        "# Decisions — test-repo",
        "",
        "```",
        "## D-NNNN — Format example inside fence",
        "```",
        "",
        "---",
    ]
    if include_custom_notes:
        parts.extend(["", "## Notes", "", "Human custom section preserved across archive runs."])
    for idx in range(1, count + 1):
        parts.extend(
            [
                "",
                f"## D-{idx:04d} — Choice number {idx}",
                "",
                "- Date: 2026-12-12",
                "- Status: accepted",
                f"- Decision: Adopt strategy {idx} " + ("with verbose context " * 12),
                "- Rationale: Keep components isolated.",
            ]
        )
    (ctx / DECISIONS_FILE).write_text("\n".join(parts) + "\n", encoding="utf-8")


def test_archive_decisions_dry_run_real_and_idempotent(git_repo: Path) -> None:
    init_context(git_repo)
    _seed_decisions(git_repo, 6)
    ctx = context_dir(git_repo)
    original = (ctx / DECISIONS_FILE).read_text(encoding="utf-8")

    dry = archive_decisions(git_repo, keep=2, dry_run=True)
    assert dry["archived_count"] == 4
    assert dry["kept_count"] == 2
    assert dry["archived_ids"] == ["D-0001", "D-0002", "D-0003", "D-0004"]
    assert dry["tokens_saved"] > 0
    assert (ctx / DECISIONS_FILE).read_text(encoding="utf-8") == original
    assert not (ctx / ARCHIVE_DIR).exists()

    real = archive_decisions(git_repo, keep=2)
    assert real["archived_count"] == 4
    assert real["kept_count"] == 2
    assert real["after_tokens"] < real["before_tokens"]

    active_text = (ctx / DECISIONS_FILE).read_text(encoding="utf-8")
    assert "## D-NNNN — Format example inside fence" in active_text
    assert "## Notes" in active_text
    assert "Human custom section preserved across archive runs." in active_text
    assert ARCHIVED_INDEX_MARKER in active_text
    assert "- **D-0001** — Choice number 1" in active_text
    assert "- **D-0004** — Choice number 4" in active_text
    assert "## D-0005 — Choice number 5" in active_text
    assert "## D-0006 — Choice number 6" in active_text
    assert "## D-0001" not in active_text

    archive_text = (ctx / ARCHIVE_DIR / DECISIONS_ARCHIVE_FILE).read_text(encoding="utf-8")
    for idx in range(1, 5):
        assert f"## D-{idx:04d} — Choice number {idx}" in archive_text
    assert "## D-0005" not in archive_text

    noop = archive_decisions(git_repo, keep=2)
    assert noop["archived_count"] == 0
    assert noop["kept_count"] == 2
    assert noop["tokens_saved"] == 0

    tighter = archive_decisions(git_repo, keep=1)
    assert tighter["archived_count"] == 1
    assert tighter["archived_ids"] == ["D-0005"]
    merged_archive = (ctx / ARCHIVE_DIR / DECISIONS_ARCHIVE_FILE).read_text(encoding="utf-8")
    for idx in range(1, 6):
        assert merged_archive.count(f"## D-{idx:04d} —") == 1


def test_record_decision_respects_archived_ids_even_when_keep_zero(git_repo: Path) -> None:
    init_context(git_repo)
    _seed_decisions(git_repo, 5, include_custom_notes=False)

    res_archive = archive_decisions(git_repo, keep=0)
    assert res_archive["archived_count"] == 5
    assert res_archive["kept_count"] == 0

    server = build_server(git_repo)
    resp = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "record_decision",
                "arguments": {"title": "Post-archive decision", "decision": "Continue numbering cleanly"},
            },
        }
    )
    payload = json.loads(resp["result"]["content"][0]["text"])
    assert payload["recorded"] == "D-0006"


def test_archive_completed_steps_preserves_validation_and_git_delta(git_repo: Path) -> None:
    init_context(git_repo)
    state = load_state(git_repo)
    state.completed_steps = [CompletedStep(description=f"step {i}", commit=f"{i:07x}") for i in range(1, 11)]
    save_state(git_repo, state)
    ctx = context_dir(git_repo)

    dry = archive_completed_steps(git_repo, keep=3, dry_run=True)
    assert dry["archived_count"] == 7
    assert dry["kept_count"] == 3
    assert dry["tokens_saved"] > 0
    assert not (ctx / ARCHIVE_DIR / COMPLETED_STEPS_ARCHIVE_FILE).exists()
    assert len(load_state(git_repo).completed_steps) == 10

    real = archive_completed_steps(git_repo, keep=3)
    assert real["archived_count"] == 7
    assert real["kept_count"] == 3
    assert real["after_handoff_tokens"] < real["before_handoff_tokens"]
    assert real["after_state_tokens"] < real["before_state_tokens"]
    assert validate_context(git_repo) == []

    archive_text = (ctx / ARCHIVE_DIR / COMPLETED_STEPS_ARCHIVE_FILE).read_text(encoding="utf-8")
    for i in range(1, 8):
        assert f"- [x] step {i} (`{i:07x}`)" in archive_text
    assert "step 8" not in archive_text

    # Idempotent repeat with same keep
    noop = archive_completed_steps(git_repo, keep=3)
    assert noop["archived_count"] == 0

    # Archiving one more step dedupes exact lines
    archive_completed_steps(git_repo, keep=2)
    archive_text_2 = (ctx / ARCHIVE_DIR / COMPLETED_STEPS_ARCHIVE_FILE).read_text(encoding="utf-8")
    assert archive_text_2.count("step 1") == 1
    assert "step 8" in archive_text_2

    # Subsequent commit + refresh_git_facts must NOT re-add already archived old commits
    (git_repo / "feature.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "feature.py"], cwd=git_repo, check=True)
    subprocess.run(["git", "commit", "-m", "feat: new commit after archive"], cwd=git_repo, check=True)
    refreshed, added = refresh_git_facts(load_state(git_repo), git_repo)
    assert added == 1
    assert [s.description for s in refreshed.completed_steps] == [
        "step 9",
        "step 10",
        "feat: new commit after archive",
    ]


def test_cli_context_and_context_archive(git_repo: Path) -> None:
    init_context(git_repo)
    _seed_decisions(git_repo, 5, include_custom_notes=False)
    state = load_state(git_repo)
    state.completed_steps = [CompletedStep(description=f"step {i}", commit=f"{i:07x}") for i in range(1, 7)]
    save_state(git_repo, state)

    runner = CliRunner()
    ctx_res = runner.invoke(app, ["context", "--path", str(git_repo), "--window", "2000", "--json"])
    assert ctx_res.exit_code == 0, ctx_res.output
    ctx_payload = json.loads(ctx_res.output)
    assert ctx_payload["window_tokens"] == 2000

    bad_res = runner.invoke(
        app,
        ["context", "archive", "--path", str(git_repo), "--decisions-only", "--steps-only"],
    )
    assert bad_res.exit_code == 1

    dry_res = runner.invoke(
        app,
        [
            "context",
            "archive",
            "--path",
            str(git_repo),
            "--keep-decisions",
            "2",
            "--decisions-only",
            "--dry-run",
            "--json",
        ],
    )
    assert dry_res.exit_code == 0, dry_res.output
    dry_payload = json.loads(dry_res.output)
    assert dry_payload["dry_run"] is True
    assert dry_payload["decisions"]["archived_count"] == 3
    assert dry_payload["completed_steps"] is None

    steps_res = runner.invoke(
        app,
        [
            "context",
            "archive",
            "--path",
            str(git_repo),
            "--keep-steps",
            "2",
            "--steps-only",
            "--json",
        ],
    )
    assert steps_res.exit_code == 0, steps_res.output
    steps_payload = json.loads(steps_res.output)
    assert steps_payload["decisions"] is None
    assert steps_payload["completed_steps"]["archived_count"] == 4
