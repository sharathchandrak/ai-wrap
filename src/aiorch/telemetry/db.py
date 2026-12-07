"""Local SQLite telemetry (Phase 2: ``compression_runs``).

Repo telemetry lives in ``.ai-context/local/telemetry.db`` (gitignored, machine-local).
Global quota windows and provider cooldowns live in ``~/.ai-wrap/telemetry.db``.
stdlib sqlite3 only, WAL mode.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from aiorch.config import ProviderConfig, global_home
from aiorch.state.store import LOCAL_DIR, context_dir

PHASE3_SCHEMA = """
CREATE TABLE IF NOT EXISTS provider_windows (
    provider TEXT NOT NULL,
    bucket_start TEXT NOT NULL,          -- legacy UTC hour bucket, ISO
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
CREATE INDEX IF NOT EXISTS idx_request_log_provider_ts ON request_log (provider, ts);
CREATE TABLE IF NOT EXISTS runtime_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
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

GLOBAL_SCHEMA = """
CREATE TABLE IF NOT EXISTS cooldowns (
    provider TEXT PRIMARY KEY,
    until TEXT NOT NULL,                 -- ISO timestamp
    reason TEXT
);
CREATE TABLE IF NOT EXISTS quota_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    provider TEXT NOT NULL,
    prompt_tokens INTEGER DEFAULT 0,
    completion_tokens INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_quota_events_provider_ts ON quota_events (provider, ts);
"""

_INIT_LOCK = threading.Lock()
_INITIALIZED_DBS: set[Path] = set()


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


def global_db_path() -> Path:
    return global_home() / "telemetry.db"


@contextmanager
def _connect_path(path: Path, schema: str) -> Iterator[sqlite3.Connection]:
    resolved = path.resolve()
    with _INIT_LOCK:
        needs_init = (resolved not in _INITIALIZED_DBS) or (not resolved.exists())
        resolved.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(resolved, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=10000;")
        if needs_init:
            try:
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.executescript(schema)
                conn.commit()
            except BaseException:
                conn.close()
                raise
            _INITIALIZED_DBS.add(resolved)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


@contextmanager
def connect(root: Path) -> Iterator[sqlite3.Connection]:
    with _connect_path(db_path(root), SCHEMA) as conn:
        yield conn


@contextmanager
def connect_global() -> Iterator[sqlite3.Connection]:
    with _connect_path(global_db_path(), GLOBAL_SCHEMA) as conn:
        yield conn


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


# --- Runtime state + Phase 3: global quota windows, cooldowns, request log ---


def get_runtime_state(root: Path, key: str) -> str | None:
    """Read a machine-local runtime value without creating telemetry.db."""
    if not db_path(root).exists():
        return None
    with connect(root) as conn:
        row = conn.execute("SELECT value FROM runtime_state WHERE key = ?", (key,)).fetchone()
    return str(row["value"]) if row else None


def set_runtime_state(root: Path, key: str, value: str) -> None:
    with connect(root) as conn:
        conn.execute(
            "INSERT INTO runtime_state (key, value) VALUES (?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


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
    """Log one upstream attempt and charge global rolling quota on HTTP 200."""
    now_iso = datetime.now(UTC).isoformat()
    with connect(root) as conn:
        conn.execute(
            "INSERT INTO request_log (ts, provider, model, tier, route_reason, status, failover_from,"
            " prompt_tokens, completion_tokens, latency_ms, error) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                now_iso,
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
    if status == 200:
        with connect_global() as gconn:
            gconn.execute(
                "INSERT INTO quota_events (ts, provider, prompt_tokens, completion_tokens) VALUES (?,?,?,?)",
                (now_iso, provider, prompt_tokens, completion_tokens),
            )


def window_usage(root: Path, provider: str, minutes: int = 60) -> tuple[int, int]:
    """(requests, total_tokens) inside the trailing rolling window. (0, 0) if no global db."""
    del root  # rolling quota is machine/key-global across repositories
    if not global_db_path().exists():
        return (0, 0)
    cutoff = (datetime.now(UTC) - timedelta(minutes=minutes)).isoformat()
    with connect_global() as gconn:
        row = gconn.execute(
            "SELECT COUNT(*) AS r,"
            " COALESCE(SUM(prompt_tokens + completion_tokens), 0) AS t"
            " FROM quota_events WHERE provider = ? AND ts >= ?",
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
    del root
    until = (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat()
    with connect_global() as gconn:
        gconn.execute(
            "INSERT INTO cooldowns (provider, until, reason) VALUES (?,?,?)"
            " ON CONFLICT(provider) DO UPDATE SET until = excluded.until, reason = excluded.reason",
            (provider, until, reason),
        )


def clear_cooldown(root: Path, provider: str) -> bool:
    """Delete a provider's cooldown row (manual dashboard action). True if cleared."""
    del root
    if not global_db_path().exists():
        return False
    with connect_global() as gconn:
        cursor = gconn.execute("DELETE FROM cooldowns WHERE provider = ?", (provider,))
    return cursor.rowcount > 0


def get_cooldown(root: Path, provider: str) -> str | None:
    """ISO timestamp of the active cooldown, or None if expired/absent."""
    del root
    if not global_db_path().exists():
        return None
    with connect_global() as gconn:
        row = gconn.execute("SELECT until FROM cooldowns WHERE provider = ?", (provider,)).fetchone()
    if row and str(row["until"]) > datetime.now(UTC).isoformat():
        return str(row["until"])
    return None
