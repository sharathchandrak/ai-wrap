from __future__ import annotations

import sqlite3
from pathlib import Path

from aiorch.telemetry.db import RunMetrics, db_path, record_run, roi_summary


def test_roi_none_before_any_runs(tmp_path: Path) -> None:
    assert roi_summary(tmp_path) is None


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
