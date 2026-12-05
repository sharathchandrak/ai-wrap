"""Local SQLite telemetry (Phase 2: ``compression_runs``).

Lives in ``.ai-context/local/telemetry.db`` — gitignored, machine-local,
never committed (ADR-001 D2). stdlib sqlite3 only, WAL mode.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from aiorch.config import ProviderConfig
from aiorch.state.store import LOCAL_DIR, context_dir

PHASE3_SCHEMA = """
CREATE TABLE IF NOT EXISTS provider_windows (
    provider TEXT NOT NULL,
    bucket_start TEXT NOT NULL,          -- UTC hour bucket, ISO
    requests INTEGER NOT NULL DEFAULT 0,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (provider, bucket_start)
);
CREATE TABLE IF NOT EXISTS cooldowns (
    provider TEXT PRIMARY KEY,
    until TEXT NOT NULL,                 -- ISO timestamp
    reason TEXT
);
CREATE TABLE IF NOT EXISTS request_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    provider TEXT,
    model TEXT,
    tier TEXT,
    route_reason TEXT,
    status INTEGER,
    failover_from TEXT,
    prompt_tokens INTEGER DEFAULT 0,
    completion_tokens INTEGER DEFAULT 0,
    latency_ms INTEGER DEFAULT 0,
    error TEXT
);
"""
# Privacy contract (guardrail 4): request_log stores routing/token metadata
# only — NEVER message content, prompts, diffs, or API keys.

SCHEMA = (
    """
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
    + PHASE3_SCHEMA
)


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
        conn.executescript(SCHEMA)  # multiple CREATE TABLE IF NOT EXISTS statements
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


# --- Phase 3: quota windows, cooldowns, request log -------------------------


def _hour_bucket() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:00:00+00:00")


def record_request(
    root: Path,
    *,
    provider: str,
    model: str = "",
    tier: str = "",
    route_reason: str = "",
    status: int = 0,
    failover_from: str | None = None,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    latency_ms: int = 0,
    error: str = "",
) -> None:
    """Log one upstream attempt and charge its rolling hourly window."""
    with connect(root) as conn:
        conn.execute(
            "INSERT INTO request_log (ts, provider, model, tier, route_reason, status, failover_from,"
            " prompt_tokens, completion_tokens, latency_ms, error) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                datetime.now(UTC).isoformat(),
                provider,
                model,
                tier,
                route_reason,
                status,
                failover_from,
                prompt_tokens,
                completion_tokens,
                latency_ms,
                error[:300],
            ),
        )
        conn.execute(
            "INSERT INTO provider_windows (provider, bucket_start, requests, prompt_tokens, completion_tokens)"
            " VALUES (?,?,1,?,?) ON CONFLICT(provider, bucket_start) DO UPDATE SET"
            " requests = requests + 1,"
            " prompt_tokens = prompt_tokens + excluded.prompt_tokens,"
            " completion_tokens = completion_tokens + excluded.completion_tokens",
            (provider, _hour_bucket(), prompt_tokens, completion_tokens),
        )


def window_usage(root: Path, provider: str, minutes: int = 60) -> tuple[int, int]:
    """(requests, total_tokens) inside the trailing window. (0, 0) if no db."""
    if not db_path(root).exists():
        return (0, 0)
    cutoff = (datetime.now(UTC) - timedelta(minutes=minutes)).isoformat()
    with connect(root) as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(requests), 0) AS r,"
            " COALESCE(SUM(prompt_tokens + completion_tokens), 0) AS t"
            " FROM provider_windows WHERE provider = ? AND bucket_start >= ?",
            (provider, cutoff),
        ).fetchone()
    return int(row["r"]), int(row["t"])


def usage_ratio(root: Path, provider: str, cfg: ProviderConfig) -> float:
    """Max of request/token utilization vs. caps; 0.0 when uncapped."""
    requests, tokens = window_usage(root, provider)
    ratios = []
    if cfg.hourly_request_cap > 0:
        ratios.append(requests / cfg.hourly_request_cap)
    if cfg.hourly_token_cap > 0:
        ratios.append(tokens / cfg.hourly_token_cap)
    return max(ratios, default=0.0)


def set_cooldown(root: Path, provider: str, seconds: float, reason: str) -> None:
    until = (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat()
    with connect(root) as conn:
        conn.execute(
            "INSERT INTO cooldowns (provider, until, reason) VALUES (?,?,?)"
            " ON CONFLICT(provider) DO UPDATE SET until = excluded.until, reason = excluded.reason",
            (provider, until, reason),
        )


def clear_cooldown(root: Path, provider: str) -> bool:
    """Delete a provider's cooldown row (manual dashboard action). True if cleared."""
    if not db_path(root).exists():
        return False
    with connect(root) as conn:
        cursor = conn.execute("DELETE FROM cooldowns WHERE provider = ?", (provider,))
    return cursor.rowcount > 0


def get_cooldown(root: Path, provider: str) -> str | None:
    """ISO timestamp of the active cooldown, or None if expired/absent."""
    if not db_path(root).exists():
        return None
    with connect(root) as conn:
        row = conn.execute("SELECT until FROM cooldowns WHERE provider = ?", (provider,)).fetchone()
    if row and str(row["until"]) > datetime.now(UTC).isoformat():
        return str(row["until"])
    return None
