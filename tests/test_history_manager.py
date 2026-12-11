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


# --------------------------------------------------------------------------- Phase A1 Stage 2


def _init_dir(root: Path) -> None:
    (root / ".ai-context").mkdir(parents=True, exist_ok=True)


def test_compression_rows_show_offload_modes_and_keep_legacy_rows(tmp_path: Path) -> None:
    _init_dir(tmp_path)
    record_run(
        tmp_path,
        RunMetrics(
            kind="diff",
            model="deterministic",
            mode="deterministic",
            raw_est_tokens=900,
            emitted_est_tokens=300,
            net_tokens_saved=600,
        ),
    )
    record_run(
        tmp_path,
        RunMetrics(
            kind="log",
            model="m",
            mode="deterministic_fallback",
            fidelity_status="failed",
            raw_est_tokens=2000,
            emitted_est_tokens=500,
            net_tokens_saved=1500,
        ),
    )
    record_run(tmp_path, RunMetrics(kind="diff", model="m", mode="hybrid", raw_est_tokens=800, emitted_est_tokens=200))
    record_run(tmp_path, RunMetrics(kind="log", model="old", prompt_tokens=20, eval_tokens=10, input_est_tokens=99))
    record_run(tmp_path, RunMetrics(kind="diff", model="x", mode="weird-mode-name", raw_est_tokens=10))

    rows = {r["id"]: r for r in query_history(tmp_path, kind="compression", since="1d")}
    det, fallback, hybrid, legacy, odd = (rows[i] for i in (1, 2, 3, 4, 5))
    assert det["summary"] == "diff [det] 900->300t saved=600t" and det["tokens"] == 300
    assert fallback["summary"] == "log [fallback] 2000->500t saved=1500t" and fallback["fidelity_status"] == "failed"
    assert "[hyb]" in hybrid["summary"] and hybrid["mode"] == "hybrid"
    assert legacy["tokens"] == 30 and legacy["summary"].startswith("log in~99 -> out 10")
    assert "[weird-mo]" in odd["summary"]
    assert all(len(r["summary"]) <= 60 for r in rows.values())
    assert {"mode", "fidelity_status", "raw_est_tokens", "emitted_est_tokens", "net_tokens_saved"} <= set(det)


def test_prune_history_clears_savings_daily_and_captures_but_keeps_hooks_log(tmp_path: Path) -> None:
    import os
    import time

    from aiorch.compress.captures import captures_dir, write_capture
    from aiorch.telemetry.db import _bump_daily, connect, daily_savings

    _init_dir(tmp_path)
    record_run(tmp_path, RunMetrics(kind="diff", model="m", prompt_tokens=1, eval_tokens=1))
    with connect(tmp_path) as conn:
        _bump_daily(conn, day="2020-01-01", local_tokens=5)
    old_path, _ = write_capture(tmp_path, kind="log", scrubbed_text="old\n")
    new_path, _ = write_capture(tmp_path, kind="log", scrubbed_text="new\n")
    assert old_path and new_path
    old_file = captures_dir(tmp_path) / Path(old_path).name
    ancient = time.time() - 90 * 86400
    os.utime(old_file, (ancient, ancient))
    hooks_log = tmp_path / ".ai-context" / "local" / "logs" / "hooks.log"
    hooks_log.write_text("keep me\n", encoding="utf-8")

    aged = prune_history(tmp_path, older_than="30d", include_global=False)
    assert aged["savings_daily"] == 1 and aged["captures"] == 1
    assert not old_file.exists() and (captures_dir(tmp_path) / Path(new_path).name).exists()
    assert {d["day"] for d in daily_savings(tmp_path)} != {"2020-01-01"}

    everything = prune_history(tmp_path, older_than="all", include_global=False)
    assert everything["captures"] == 1 and everything["savings_daily"] >= 1
    assert list(captures_dir(tmp_path).glob("*.log")) == []
    assert hooks_log.read_text(encoding="utf-8") == "keep me\n"


def test_prune_history_prunes_captures_even_without_telemetry_db(tmp_path: Path) -> None:
    from aiorch.compress.captures import captures_dir, write_capture
    from aiorch.telemetry.db import db_path

    _init_dir(tmp_path)
    write_capture(tmp_path, kind="diff", scrubbed_text="x\n")
    assert not db_path(tmp_path).exists()
    counts = prune_history(tmp_path, older_than="all", include_global=False)
    assert counts["captures"] == 1 and counts["compression_runs"] == 0
    assert list(captures_dir(tmp_path).glob("*.log")) == []


def test_prune_history_metrics_only_preserves_handoff_checkpoints(git_repo: Path) -> None:
    from aiorch.compress.captures import captures_dir, write_capture
    from aiorch.telemetry.db import record_request

    init_context(git_repo)
    state = load_state(git_repo)
    state.current_objective = "Preserve me"
    save_state(git_repo, state, trigger="update")
    record_run(git_repo, RunMetrics(kind="diff", model="m", prompt_tokens=100, eval_tokens=50, net_tokens_saved=80))
    record_request(git_repo, provider="local", status=200, prompt_tokens=20, completion_tokens=5)
    cap_path, _ = write_capture(git_repo, kind="log", scrubbed_text="boom\n")
    assert cap_path is not None
    hooks_log = git_repo / ".ai-context" / "local" / "logs" / "hooks.log"
    hooks_log.write_text("keep hook log\n", encoding="utf-8")

    runner = CliRunner()
    res = runner.invoke(
        app,
        ["history", "prune", "--path", str(git_repo), "--older-than", "all", "--metrics-only", "--repo-only"],
    )
    assert res.exit_code == 0, res.output
    assert "handoff_checkpoints=0" in res.output
    assert "compression_runs=1" in res.output and "captures=1" in res.output
    assert query_history(git_repo, kind="compression", since="all") == []
    assert query_history(git_repo, kind="request", since="all") == []
    checkpoints = query_history(git_repo, kind="handoff", since="all")
    assert len(checkpoints) >= 1 and checkpoints[0]["summary"] == "Preserve me"
    assert list(captures_dir(git_repo).glob("*.log")) == []
    assert hooks_log.read_text(encoding="utf-8") == "keep hook log\n"
