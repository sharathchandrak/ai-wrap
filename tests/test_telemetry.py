from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from aiorch.config import ProviderConfig
from aiorch.status import roi_metrics, status_report
from aiorch.telemetry.db import (
    RunMetrics,
    collect_repo_metrics,
    connect,
    connect_global,
    daily_savings,
    db_path,
    get_runtime_state,
    record_cache_hit,
    record_request,
    record_run,
    record_tier0_run,
    roi_summary,
    set_runtime_state,
    usage_ratio,
    window_usage,
)


def test_roi_none_before_any_runs(tmp_path: Path) -> None:
    assert roi_summary(tmp_path) is None
    assert get_runtime_state(tmp_path, "active_provider") is None
    assert not db_path(tmp_path).exists()


def test_record_and_summarize(tmp_path: Path) -> None:
    record_run(tmp_path, RunMetrics(kind="diff", model="m", prompt_tokens=100, eval_tokens=50, input_est_tokens=500))
    record_run(tmp_path, RunMetrics(kind="log", model="m", prompt_tokens=20, eval_tokens=10))
    record_run(tmp_path, RunMetrics(kind="diff", model="m", status="error", error="offline"))
    roi = roi_summary(tmp_path)
    assert roi is not None
    assert "2 run(s)" in roi  # error runs excluded
    assert "180" in roi  # 150 + 30 tokens kept local
    assert db_path(tmp_path).exists()


def test_error_run_is_recorded_with_message(tmp_path: Path) -> None:
    record_run(tmp_path, RunMetrics(kind="diff", model="m", status="error", error="cannot connect"))
    with sqlite3.connect(db_path(tmp_path)) as conn:
        row = conn.execute("SELECT status, error FROM compression_runs").fetchone()
    assert row == ("error", "cannot connect")


def test_rolling_60m_window_and_failed_requests_excluded(tmp_path: Path) -> None:
    # Failed attempts must NOT consume quota caps.
    record_request(tmp_path, provider="claude", status=429, prompt_tokens=999, completion_tokens=1)
    record_request(tmp_path, provider="claude", status=0, error="timeout")
    assert window_usage(tmp_path, "claude") == (0, 0)

    # Insert one event 5m ago (inside window) and one 65m ago (outside window).
    now = datetime.now(UTC)
    with connect_global() as gconn:
        gconn.execute(
            "INSERT INTO quota_events (ts, provider, prompt_tokens, completion_tokens) VALUES (?,?,?,?)",
            ((now - timedelta(minutes=65)).isoformat(), "claude", 500, 100),
        )
        gconn.execute(
            "INSERT INTO quota_events (ts, provider, prompt_tokens, completion_tokens) VALUES (?,?,?,?)",
            ((now - timedelta(minutes=5)).isoformat(), "claude", 40, 10),
        )
    assert window_usage(tmp_path, "claude", minutes=60) == (1, 50)


def test_status_handles_phase2_db_and_custom_ollama_roi(tmp_path: Path) -> None:
    # Phase 2 DB with only compression_runs table: status_report must migrate/handle cleanly.
    p = db_path(tmp_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(p) as conn:
        conn.execute(
            "CREATE TABLE compression_runs (id INTEGER PRIMARY KEY, ts TEXT, kind TEXT, model TEXT,"
            " status TEXT, prompt_tokens INTEGER, eval_tokens INTEGER, input_est_tokens INTEGER,"
            " ttft_ms INTEGER, total_ms INTEGER, error TEXT)"
        )
        conn.commit()
    with connect(tmp_path) as _:
        pass
    report = status_report(tmp_path)
    assert report["roi"]["local_tokens"] == 0

    record_request(tmp_path, provider="desktop", status=200, prompt_tokens=100, completion_tokens=50, is_local=True)
    record_request(tmp_path, provider="claude", status=200, prompt_tokens=50, completion_tokens=0)
    roi = roi_metrics(tmp_path, local_providers={"local", "desktop"})
    assert roi["local_tokens"] == 150
    assert roi["cloud_tokens"] == 50

    set_runtime_state(tmp_path, "active_provider", "desktop")
    assert get_runtime_state(tmp_path, "active_provider") == "desktop"

    record_run(tmp_path, RunMetrics(kind="diff", model="m", prompt_tokens=200, eval_tokens=50))
    record_cache_hit(tmp_path, 120)
    record_tier0_run(tmp_path)
    days = daily_savings(tmp_path)
    assert len(days) == 1
    assert days[0]["local_tokens"] == 150
    assert days[0]["cloud_tokens"] == 50
    assert days[0]["compression_tokens"] == 250
    assert days[0]["cache_hits"] == 1
    assert days[0]["cache_tokens_saved"] == 120
    assert days[0]["tier0_runs"] == 1
    assert status_report(tmp_path)["daily_savings"] == days


# --------------------------------------------------------------------------- Phase A1 Stage 2: schema v3

V2_COMPRESSION_DDL = (
    "CREATE TABLE compression_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, kind TEXT NOT NULL,"
    " model TEXT NOT NULL, status TEXT NOT NULL, prompt_tokens INTEGER NOT NULL DEFAULT 0,"
    " eval_tokens INTEGER NOT NULL DEFAULT 0, input_est_tokens INTEGER NOT NULL DEFAULT 0,"
    " ttft_ms INTEGER NOT NULL DEFAULT 0, total_ms INTEGER NOT NULL DEFAULT 0, error TEXT)"
)
V3_COLUMNS = {"mode", "fidelity_status", "raw_est_tokens", "emitted_est_tokens", "net_tokens_saved", "fidelity_warning"}


def _make_v2_db(root: Path) -> Path:
    p = db_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(p) as conn:
        conn.execute(V2_COMPRESSION_DDL)
        conn.execute(
            "INSERT INTO compression_runs (ts, kind, model, status, prompt_tokens, eval_tokens)"
            " VALUES ('2026-01-01T00:00:00+00:00', 'diff', 'old', 'ok', 70, 30)"
        )
        conn.execute("PRAGMA user_version = 2")
    return p


def _columns(p: Path) -> set[str]:
    with sqlite3.connect(p) as conn:
        return {str(r[1]) for r in conn.execute("PRAGMA table_info(compression_runs)")}


def test_v2_db_migrates_to_v3_preserving_rows_and_defaults(tmp_path: Path) -> None:
    p = _make_v2_db(tmp_path)
    with connect(tmp_path) as conn:
        row = conn.execute("SELECT * FROM compression_runs").fetchone()
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
    assert V3_COLUMNS <= _columns(p)
    assert row["model"] == "old" and row["mode"] == "hybrid" and row["raw_est_tokens"] == 0
    assert row["fidelity_status"] == "not_applicable" and row["fidelity_warning"] == ""
    assert (p.with_suffix(".lock")).exists()


def test_migrate_local_schema_is_idempotent_and_recovers_partial_columns(tmp_path: Path) -> None:
    from aiorch.telemetry.db import _migrate_local_schema

    p = db_path(tmp_path)
    p.parent.mkdir(parents=True)
    with sqlite3.connect(p) as conn:
        conn.execute(V2_COMPRESSION_DDL)
        conn.execute("ALTER TABLE compression_runs ADD COLUMN mode TEXT NOT NULL DEFAULT 'hybrid'")
        _migrate_local_schema(conn)
        _migrate_local_schema(conn)
    assert V3_COLUMNS <= _columns(p)


def test_failed_migration_rolls_back_and_keeps_old_version(tmp_path: Path, monkeypatch) -> None:
    import pytest

    import aiorch.telemetry.db as dbmod

    p = _make_v2_db(tmp_path)

    def boom(_conn: sqlite3.Connection) -> None:
        raise RuntimeError("migration exploded")

    monkeypatch.setattr(dbmod, "_migrate_local_schema", boom)
    monkeypatch.setattr(dbmod, "_INITIALIZED_DBS", set())
    with pytest.raises(RuntimeError, match="exploded"):
        with connect(tmp_path):
            pass
    with sqlite3.connect(p) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 2


def test_concurrent_processes_migrate_a_v2_db_exactly_once(tmp_path: Path) -> None:
    import subprocess
    import sys

    p = _make_v2_db(tmp_path)
    code = (
        "import sys; from pathlib import Path; from aiorch.telemetry.db import connect\n"
        "with connect(Path(sys.argv[1])) as c: c.execute('SELECT COUNT(*) FROM compression_runs').fetchone()\n"
    )
    procs = [
        subprocess.Popen([sys.executable, "-c", code, str(tmp_path)], stderr=subprocess.PIPE, text=True)
        for _ in range(4)
    ]
    results = [(proc.wait(timeout=60), proc.stderr.read() if proc.stderr else "") for proc in procs]
    assert all(rc == 0 for rc, _ in results), results
    assert V3_COLUMNS <= _columns(p)
    with sqlite3.connect(p) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3


def test_v085_style_explicit_column_queries_work_on_v3_db(tmp_path: Path) -> None:
    record_run(
        tmp_path,
        RunMetrics(kind="diff", model="m", prompt_tokens=5, eval_tokens=6, raw_est_tokens=900, net_tokens_saved=400),
    )
    with sqlite3.connect(db_path(tmp_path)) as conn:  # what a rolled-back v0.8.5 would run
        conn.execute(
            "INSERT INTO compression_runs (ts, kind, model, status, prompt_tokens, eval_tokens,"
            " input_est_tokens, ttft_ms, total_ms, error) VALUES ('t','log','m','ok',1,2,3,4,5,'')"
        )
        rows = conn.execute("SELECT kind, prompt_tokens, eval_tokens FROM compression_runs ORDER BY id").fetchall()
    assert rows == [("diff", 5, 6), ("log", 1, 2)]


def test_roi_summary_prefers_net_tokens_on_v3_rows_and_falls_back_on_legacy(tmp_path: Path) -> None:
    record_run(tmp_path, RunMetrics(kind="diff", model="deterministic", raw_est_tokens=1000, net_tokens_saved=700))
    record_run(tmp_path, RunMetrics(kind="log", model="m", prompt_tokens=20, eval_tokens=10))  # legacy-style row
    roi = roi_summary(tmp_path)
    assert roi is not None and "2 run(s)" in roi and "730" in roi


def test_fidelity_warning_is_truncated_to_120_chars(tmp_path: Path) -> None:
    record_run(tmp_path, RunMetrics(kind="diff", model="m", fidelity_warning="x" * 500))
    with connect(tmp_path) as conn:
        assert len(conn.execute("SELECT fidelity_warning FROM compression_runs").fetchone()[0]) == 120


def test_legacy_schema_constants_are_still_importable_and_multistatement() -> None:
    from aiorch.telemetry.db import GLOBAL_SCHEMA, PHASE3_SCHEMA, SCHEMA

    assert "compression_runs" in SCHEMA and "fidelity_warning" in SCHEMA
    assert "quota_events" in GLOBAL_SCHEMA and "handoff_checkpoints" in PHASE3_SCHEMA


def test_reopening_an_up_to_date_db_in_a_fresh_process_cache_skips_migration(tmp_path: Path, monkeypatch) -> None:
    import aiorch.telemetry.db as dbmod

    record_run(tmp_path, RunMetrics(kind="diff", model="m"))
    monkeypatch.setattr(dbmod, "_INITIALIZED_DBS", set())  # simulate a new process
    with connect(tmp_path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
        assert conn.execute("SELECT COUNT(*) FROM compression_runs").fetchone()[0] == 1


def test_local_requests_excluded_from_quota_events_and_usage_ratio(tmp_path: Path) -> None:
    record_request(tmp_path, provider="local", status=200, prompt_tokens=200, completion_tokens=50)
    record_request(
        tmp_path,
        provider="remote_ollama",
        status=200,
        prompt_tokens=300,
        completion_tokens=100,
        local_providers={"local", "remote_ollama"},
    )
    assert window_usage(tmp_path, "local") == (0, 0)
    assert window_usage(tmp_path, "remote_ollama") == (0, 0)
    assert usage_ratio(tmp_path, "local", ProviderConfig(adapter="ollama", hourly_request_cap=5)) == 0.0
    assert usage_ratio(tmp_path, "remote_ollama", ProviderConfig(adapter="ollama", hourly_token_cap=10)) == 0.0

    snap = collect_repo_metrics(tmp_path, {"local", "remote_ollama"})
    assert snap["local_proxy_tokens"] == 650
    assert snap["cloud_proxy_tokens"] == 0
    assert snap["proxy_offload_ratio"] == 1.0


def test_record_run_credits_net_tokens_saved_into_savings_daily(tmp_path: Path) -> None:
    record_run(
        tmp_path,
        RunMetrics(
            kind="diff",
            model="m",
            prompt_tokens=500,
            eval_tokens=200,
            raw_est_tokens=1000,
            net_tokens_saved=800,
        ),
    )
    assert daily_savings(tmp_path)[0]["compression_tokens"] == 800
    assert collect_repo_metrics(tmp_path)["compression_local_compute_tokens"] == 700


def test_ai_wrap_no_telemetry_skips_metrics_and_captures_but_preserves_state(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    from aiorch.cache.semantic import lookup_qa, store_qa
    from aiorch.compress.captures import write_capture
    from aiorch.compress.ollama_client import OllamaClient
    from aiorch.state.store import init_context
    from aiorch.telemetry.db import record_handoff_checkpoint, telemetry_disabled

    init_context(git_repo)
    client = OllamaClient(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"embeddings": [[1.0, 0.0, 0.0]]}))
    )
    store_qa(git_repo, "How are checks run?", "Use ai-wrap check.", client=client)

    monkeypatch.setenv("AI_WRAP_NO_TELEMETRY", "1")
    assert telemetry_disabled() is True
    record_run(git_repo, RunMetrics(kind="diff", model="m", prompt_tokens=100, eval_tokens=50, net_tokens_saved=90))
    record_cache_hit(git_repo, 120)
    record_tier0_run(git_repo)
    record_request(git_repo, provider="local", status=200, prompt_tokens=50, completion_tokens=10)
    cap_path, _ = write_capture(git_repo, kind="diff", scrubbed_text="diff --git a/x b/x\n")
    assert cap_path is None
    assert not (git_repo / ".ai-context" / "local" / "logs" / "captures").exists()
    assert daily_savings(git_repo) == []
    with connect(git_repo) as conn:
        assert conn.execute("SELECT COUNT(*) FROM compression_runs").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM request_log").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM handoff_checkpoints").fetchone()[0] == 1

    # Exact + semantic cache lookup still works without bumping hit counters or daily savings.
    monkeypatch.setenv("AI_WRAP_NO_TELEMETRY", "true")
    match = lookup_qa(git_repo, "How are checks run", client=client)
    assert match is not None and match.hits == 0
    assert daily_savings(git_repo) == []

    # Control/state records remain writable under AI_WRAP_NO_TELEMETRY.
    set_runtime_state(git_repo, "active_provider", "local")
    ckpt_id = record_handoff_checkpoint(
        git_repo,
        head_sha="abc1234",
        branch="main",
        objective="Smoke test",
        next_action="Verify",
        state_json="{}",
        handoff_md="# Handoff",
    )
    assert ckpt_id >= 2 and get_runtime_state(git_repo, "active_provider") == "local"
    assert collect_repo_metrics(git_repo)["compression_runs"] == 0
    assert daily_savings(git_repo) == []
    client.close()
