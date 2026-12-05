"""Local SQLite telemetry (Phase 2: ``compression_runs``).

Lives in ``.ai-context/local/telemetry.db`` — gitignored, machine-local,
never committed (ADR-001 D2). stdlib sqlite3 only, WAL mode.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from aiorch.state.store import LOCAL_DIR, context_dir

SCHEMA = """
CREATE TABLE IF NOT EXISTS compression_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,               -- 'diff' | 'log'
    model TEXT NOT NULL,
    status TEXT NOT NULL,             -- 'ok' | 'error'
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    eval_tokens INTEGER NOT NULL DEFAULT 0,
    input_est_tokens INTEGER NOT NULL DEFAULT 0,
    ttft_ms INTEGER NOT NULL DEFAULT 0,
    total_ms INTEGER NOT NULL DEFAULT 0,
    error TEXT
);
"""


@dataclass
class RunMetrics:
    kind: str
    model: str
    status: str = "ok"
    prompt_tokens: int = 0
    eval_tokens: int = 0
    input_est_tokens: int = 0
    ttft_ms: int = 0
    total_ms: int = 0
    error: str = ""


def db_path(root: Path) -> Path:
    return context_dir(root) / LOCAL_DIR / "telemetry.db"


@contextmanager
def connect(root: Path) -> Iterator[sqlite3.Connection]:
    path = db_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute(SCHEMA)
        yield conn
        conn.commit()
    finally:
        conn.close()


def record_run(root: Path, metrics: RunMetrics) -> None:
    with connect(root) as conn:
        conn.execute(
            "INSERT INTO compression_runs (ts, kind, model, status, prompt_tokens, eval_tokens,"
            " input_est_tokens, ttft_ms, total_ms, error) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                datetime.now(UTC).isoformat(),
                metrics.kind,
                metrics.model,
                metrics.status,
                metrics.prompt_tokens,
                metrics.eval_tokens,
                metrics.input_est_tokens,
                metrics.ttft_ms,
                metrics.total_ms,
                metrics.error,
            ),
        )


def roi_summary(root: Path) -> str | None:
    """One-line ROI string for `ai-wrap status`, or None if no successful runs."""
    if not db_path(root).exists():
        return None
    try:
        with connect(root) as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS runs, COALESCE(SUM(prompt_tokens + eval_tokens), 0) AS tokens"
                " FROM compression_runs WHERE status = 'ok'"
            ).fetchone()
    except sqlite3.Error:
        return None
    if not row or row["runs"] == 0:
        return None
    return f"{row['runs']} run(s) · {row['tokens']:,} tokens kept local (cloud cost: $0)"
