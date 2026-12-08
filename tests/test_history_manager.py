from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from aiorch.cli import app
from aiorch.state.store import init_context, load_state, save_state
from aiorch.telemetry.db import RunMetrics, record_run
from aiorch.telemetry.history import (
    diff_checkpoint,
    format_history_csv,
    prune_history,
    query_history,
    restore_checkpoint,
)


def test_handoff_checkpoints_history_diff_restore_csv_and_prune(git_repo: Path) -> None:
    init_context(git_repo)
    state = load_state(git_repo)
    state.current_objective = "Checkpoint One"
    save_state(git_repo, state, trigger="update")

    state2 = load_state(git_repo)
    state2.current_objective = "Checkpoint Two"
    save_state(git_repo, state2, trigger="update")

    record_run(git_repo, RunMetrics(kind="diff", model="llama3.2:latest", prompt_tokens=100, eval_tokens=40))

    all_rows = query_history(git_repo, kind="all", since="7d")
    assert any(r["kind"] == "handoff" for r in all_rows)
    assert any(r["kind"] == "compression" for r in all_rows)

    handoffs = [r for r in query_history(git_repo, kind="handoff") if r["summary"] == "Checkpoint One"]
    assert len(handoffs) == 1
    ckpt_id = handoffs[0]["id"]

    diff_txt = diff_checkpoint(git_repo, ckpt_id)
    assert "Checkpoint One" in diff_txt and "Checkpoint Two" in diff_txt

    restored = restore_checkpoint(git_repo, ckpt_id)
    assert restored["restored_id"] == ckpt_id
    assert load_state(git_repo).current_objective == "Checkpoint One"

    csv_text = format_history_csv(all_rows)
    assert "kind,id,ts,provider,model,status,tokens,summary" in csv_text

    runner = CliRunner()
    cli_json = runner.invoke(app, ["history", "--path", str(git_repo), "--kind", "handoff", "--json"])
    assert cli_json.exit_code == 0, cli_json.output
    assert len(json.loads(cli_json.output)) >= 2

    pruned = prune_history(git_repo, older_than="all")
    assert pruned["handoff_checkpoints"] >= 2
    assert query_history(git_repo, kind="all") == []
