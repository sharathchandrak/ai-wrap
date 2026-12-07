from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from aiorch.status import roi_metrics, status_report
from aiorch.telemetry.db import (
    RunMetrics,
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
