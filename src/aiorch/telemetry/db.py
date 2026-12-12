"""Local SQLite telemetry (Phase 2: ``compression_runs``).

Repo telemetry lives in ``.ai-context/local/telemetry.db`` (gitignored, machine-local).
Global quota windows and provider cooldowns live in ``~/.ai-wrap/telemetry.db``.
stdlib sqlite3 only, WAL mode.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from aiorch.compress.filtering import shared_context_root
from aiorch.config import (
    ConfigError,
    ProviderConfig,
    file_lock,
    global_home,
    is_local_adapter,
    load_global_config,
    local_provider_names,
)
from aiorch.state.store import LOCAL_DIR, context_dir

# Privacy contract (guardrail 4): request_log stores routing/token metadata
# only - NEVER message content, prompts, diffs, or API keys.
#
# DDL is kept as explicit single statements (executed one by one inside a BEGIN IMMEDIATE transaction)
# because ``executescript()`` issues an implicit COMMIT and cannot be rolled back on failure.
_PHASE3_DDL_STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS provider_windows (
    provider TEXT NOT NULL,
    bucket_start TEXT NOT NULL,          -- legacy UTC hour bucket, ISO
    requests INTEGER NOT NULL DEFAULT 0,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (provider, bucket_start)
)""",
    """CREATE TABLE IF NOT EXISTS cooldowns (
    provider TEXT PRIMARY KEY,
    until TEXT NOT NULL,                 -- ISO timestamp
    reason TEXT
)""",
    """CREATE TABLE IF NOT EXISTS request_log (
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
)""",
    "CREATE INDEX IF NOT EXISTS idx_request_log_provider_ts ON request_log (provider, ts)",
    """CREATE TABLE IF NOT EXISTS runtime_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS savings_daily (
    day TEXT PRIMARY KEY,
    local_tokens INTEGER NOT NULL DEFAULT 0,
    cloud_tokens INTEGER NOT NULL DEFAULT 0,
    compression_tokens INTEGER NOT NULL DEFAULT 0,
    cache_hits INTEGER NOT NULL DEFAULT 0,
    cache_tokens_saved INTEGER NOT NULL DEFAULT 0,
    tier0_runs INTEGER NOT NULL DEFAULT 0
)""",
    """CREATE TABLE IF NOT EXISTS handoff_checkpoints (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    head_sha TEXT NOT NULL DEFAULT '',
    branch TEXT NOT NULL DEFAULT '',
    objective TEXT NOT NULL DEFAULT '',
    next_action TEXT NOT NULL DEFAULT '',
    trigger TEXT NOT NULL DEFAULT 'update',
    state_json TEXT NOT NULL,
    handoff_md TEXT NOT NULL
)""",
    "CREATE INDEX IF NOT EXISTS idx_handoff_checkpoints_ts ON handoff_checkpoints (ts)",
)

_LOCAL_DDL_STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS compression_runs (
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
    error TEXT,
    mode TEXT NOT NULL DEFAULT 'hybrid',
    fidelity_status TEXT NOT NULL DEFAULT 'not_applicable',
    raw_est_tokens INTEGER NOT NULL DEFAULT 0,
    emitted_est_tokens INTEGER NOT NULL DEFAULT 0,
    net_tokens_saved INTEGER NOT NULL DEFAULT 0,
    fidelity_warning TEXT NOT NULL DEFAULT ''
)""",
    *_PHASE3_DDL_STATEMENTS,
)

_GLOBAL_DDL_STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS cooldowns (
    provider TEXT PRIMARY KEY,
    until TEXT NOT NULL,                 -- ISO timestamp
    reason TEXT
)""",
    """CREATE TABLE IF NOT EXISTS quota_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    provider TEXT NOT NULL,
    prompt_tokens INTEGER DEFAULT 0,
    completion_tokens INTEGER DEFAULT 0,
    project TEXT NOT NULL DEFAULT '',
    subscription TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    client_tag TEXT NOT NULL DEFAULT '',
    est_cost_usd REAL NOT NULL DEFAULT 0.0,
    source TEXT NOT NULL DEFAULT 'proxy'
)""",
    "CREATE INDEX IF NOT EXISTS idx_quota_events_provider_ts ON quota_events (provider, ts)",
    """CREATE TABLE IF NOT EXISTS rate_limit_snapshots (
    provider TEXT PRIMARY KEY,
    ts TEXT NOT NULL,
    remaining_requests INTEGER,
    limit_requests INTEGER,
    remaining_tokens INTEGER,
    limit_tokens INTEGER,
    reset_at TEXT NOT NULL DEFAULT ''
)""",
    """CREATE TABLE IF NOT EXISTS usage_imports (
    source TEXT NOT NULL,
    event_id TEXT NOT NULL,
    PRIMARY KEY (source, event_id)
)""",
)

# Backward-compatible joined forms (kept for any external importers).
PHASE3_SCHEMA = ";\n".join(_PHASE3_DDL_STATEMENTS) + ";\n"
SCHEMA = ";\n".join(_LOCAL_DDL_STATEMENTS) + ";\n"
GLOBAL_SCHEMA = ";\n".join(_GLOBAL_DDL_STATEMENTS) + ";\n"

_GLOBAL_QUOTA_EXTRA_COLS: tuple[tuple[str, str], ...] = (
    ("project", "TEXT NOT NULL DEFAULT ''"),
    ("subscription", "TEXT NOT NULL DEFAULT ''"),
    ("model", "TEXT NOT NULL DEFAULT ''"),
    ("client_tag", "TEXT NOT NULL DEFAULT ''"),
    ("est_cost_usd", "REAL NOT NULL DEFAULT 0.0"),
    ("source", "TEXT NOT NULL DEFAULT 'proxy'"),
)


def _migrate_global_schema(conn: sqlite3.Connection) -> None:
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(quota_events)").fetchall()}
    for col, col_def in _GLOBAL_QUOTA_EXTRA_COLS:
        if col not in cols:
            conn.execute(f"ALTER TABLE quota_events ADD COLUMN {col} {col_def}")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_quota_events_project_ts ON quota_events (project, ts)")


_LOCAL_COMPRESSION_EXTRA_COLS: tuple[tuple[str, str], ...] = (
    ("mode", "TEXT NOT NULL DEFAULT 'hybrid'"),
    ("fidelity_status", "TEXT NOT NULL DEFAULT 'not_applicable'"),
    ("raw_est_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("emitted_est_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("net_tokens_saved", "INTEGER NOT NULL DEFAULT 0"),
    ("fidelity_warning", "TEXT NOT NULL DEFAULT ''"),
)


def _migrate_local_schema(conn: sqlite3.Connection) -> None:
    """Additively add v3 ``compression_runs`` columns (rollback-safe: v0.8.5 names columns explicitly)."""
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(compression_runs)").fetchall()}
    for col, col_def in _LOCAL_COMPRESSION_EXTRA_COLS:
        if col not in cols:
            conn.execute(f"ALTER TABLE compression_runs ADD COLUMN {col} {col_def}")


_INIT_LOCK = threading.Lock()
_INITIALIZED_DBS: set[Path] = set()
LOCAL_SCHEMA_VERSION = 3
GLOBAL_SCHEMA_VERSION = 2
_TRUTHY_ENV = frozenset({"1", "true", "yes", "on"})


def telemetry_disabled() -> bool:
    """Return True when ``AI_WRAP_NO_TELEMETRY`` opts out of writing metrics/captures."""
    return os.environ.get("AI_WRAP_NO_TELEMETRY", "").strip().lower() in _TRUTHY_ENV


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
    mode: str = "hybrid"
    fidelity_status: str = "not_applicable"
    raw_est_tokens: int = 0
    emitted_est_tokens: int = 0
    net_tokens_saved: int = 0
    fidelity_warning: str = ""


def db_path(root: Path) -> Path:
    return context_dir(shared_context_root(root)) / LOCAL_DIR / "telemetry.db"


def global_db_path() -> Path:
    return global_home() / "telemetry.db"


def _init_schema_locked(conn: sqlite3.Connection, *, is_global: bool, target_ver: int) -> None:
    """Create/migrate the schema atomically. Caller holds the cross-process file lock."""
    cur_ver = int(conn.execute("PRAGMA user_version;").fetchone()[0])
    if cur_ver >= target_ver:
        return
    conn.execute("PRAGMA journal_mode=WAL;")  # must run outside any transaction
    ddl = _GLOBAL_DDL_STATEMENTS if is_global else _LOCAL_DDL_STATEMENTS
    conn.execute("BEGIN IMMEDIATE")
    try:
        for statement in ddl:
            conn.execute(statement)
        if is_global:
            _migrate_global_schema(conn)
        else:
            _migrate_local_schema(conn)
        conn.execute(f"PRAGMA user_version = {target_ver};")
        conn.commit()
    except BaseException:
        conn.rollback()  # no-op when no transaction is open
        raise


@contextmanager
def open_sqlite(
    db_file: Path,
    init_locked: Callable[[sqlite3.Connection], None],
    *,
    initialized: set[Path],
    lock_path: Path | None = None,
    thread_lock: threading.Lock | None = None,
    timeout: float = 10.0,
) -> Iterator[sqlite3.Connection]:
    """Open a WAL SQLite connection, running ``init_locked`` once under cross-process lock."""
    resolved = db_file.resolve()
    tlock = thread_lock or _INIT_LOCK
    resolved_lock = lock_path or resolved.with_suffix(".lock")
    with tlock:
        needs_check = (resolved not in initialized) or (not resolved.exists())
        resolved.parent.mkdir(parents=True, exist_ok=True)
        if needs_check:
            with file_lock(resolved_lock):
                conn = _open_initialized(resolved, timeout, init_locked)
            initialized.add(resolved)
        else:
            conn = _open(resolved, timeout)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


@contextmanager
def _connect_path(path: Path, schema: str, *, timeout: float = 10.0) -> Iterator[sqlite3.Connection]:
    is_global = schema is GLOBAL_SCHEMA
    target_ver = GLOBAL_SCHEMA_VERSION if is_global else LOCAL_SCHEMA_VERSION

    def _init(conn: sqlite3.Connection) -> None:
        _init_schema_locked(conn, is_global=is_global, target_ver=target_ver)

    with open_sqlite(path, _init, initialized=_INITIALIZED_DBS, thread_lock=_INIT_LOCK, timeout=timeout) as conn:
        yield conn


def _open(resolved: Path, timeout: float) -> sqlite3.Connection:
    conn = sqlite3.connect(resolved, timeout=timeout, isolation_level="")
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout={max(100, int(timeout * 1000))};")
    return conn


def _open_initialized(
    resolved: Path, timeout: float, init_locked: Callable[[sqlite3.Connection], None]
) -> sqlite3.Connection:
    conn = _open(resolved, timeout)
    try:
        init_locked(conn)
    except BaseException:
        conn.close()
        raise
    return conn


@contextmanager
def connect(root: Path, *, timeout: float = 10.0) -> Iterator[sqlite3.Connection]:
    with _connect_path(db_path(root), SCHEMA, timeout=timeout) as conn:
        yield conn


@contextmanager
def connect_global(*, timeout: float = 10.0) -> Iterator[sqlite3.Connection]:
    with _connect_path(global_db_path(), GLOBAL_SCHEMA, timeout=timeout) as conn:
        yield conn


def _bump_daily(
    conn: sqlite3.Connection,
    *,
    day: str | None = None,
    local_tokens: int = 0,
    cloud_tokens: int = 0,
    compression_tokens: int = 0,
    cache_hits: int = 0,
    cache_tokens_saved: int = 0,
    tier0_runs: int = 0,
) -> None:
    target_day = day or datetime.now(UTC).strftime("%Y-%m-%d")
    conn.execute(
        "INSERT INTO savings_daily"
        " (day, local_tokens, cloud_tokens, compression_tokens, cache_hits, cache_tokens_saved, tier0_runs)"
        " VALUES (?,?,?,?,?,?,?)"
        " ON CONFLICT(day) DO UPDATE SET"
        " local_tokens = local_tokens + excluded.local_tokens,"
        " cloud_tokens = cloud_tokens + excluded.cloud_tokens,"
        " compression_tokens = compression_tokens + excluded.compression_tokens,"
        " cache_hits = cache_hits + excluded.cache_hits,"
        " cache_tokens_saved = cache_tokens_saved + excluded.cache_tokens_saved,"
        " tier0_runs = tier0_runs + excluded.tier0_runs",
        (target_day, local_tokens, cloud_tokens, compression_tokens, cache_hits, cache_tokens_saved, tier0_runs),
    )


def record_run(root: Path, metrics: RunMetrics) -> None:
    if telemetry_disabled():
        return
    with connect(root) as conn:
        conn.execute(
            "INSERT INTO compression_runs (ts, kind, model, status, prompt_tokens, eval_tokens,"
            " input_est_tokens, ttft_ms, total_ms, error, mode, fidelity_status, raw_est_tokens,"
            " emitted_est_tokens, net_tokens_saved, fidelity_warning)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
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
                metrics.mode,
                metrics.fidelity_status,
                metrics.raw_est_tokens,
                metrics.emitted_est_tokens,
                metrics.net_tokens_saved,
                metrics.fidelity_warning[:120],
            ),
        )
        if metrics.status == "ok":
            raw_sum = metrics.prompt_tokens + metrics.eval_tokens
            credited = metrics.net_tokens_saved if metrics.raw_est_tokens > 0 else raw_sum
            _bump_daily(conn, compression_tokens=credited)


def record_cache_hit(root: Path, tokens_saved: int) -> None:
    if telemetry_disabled():
        return
    with connect(root) as conn:
        _bump_daily(conn, cache_hits=1, cache_tokens_saved=max(0, tokens_saved))


def record_tier0_run(root: Path) -> None:
    if telemetry_disabled():
        return
    with connect(root) as conn:
        _bump_daily(conn, tier0_runs=1)


def daily_savings(root: Path, days: int = 14) -> list[dict]:
    """Return recent daily ROI rollup rows (newest first)."""
    if not db_path(root).exists():
        return []
    with connect(root) as conn:
        rows = conn.execute(
            "SELECT day, local_tokens, cloud_tokens, compression_tokens,"
            " cache_hits, cache_tokens_saved, tier0_runs"
            " FROM savings_daily ORDER BY day DESC LIMIT ?",
            (days,),
        ).fetchall()
    return [dict(r) for r in rows]


_COMPRESSION_KINDS: tuple[str, ...] = ("shell", "tier0", "diff", "log")


def _empty_compression_by_kind() -> dict[str, dict[str, int]]:
    return {kind: {"runs": 0, "net_tokens_saved": 0} for kind in _COMPRESSION_KINDS}


def _zero_repo_metrics() -> dict[str, object]:
    return {
        "compression_runs": 0,
        "compression_net_tokens_saved": 0,
        "compression_legacy_tokens": 0,
        "compression_local_compute_tokens": 0,
        "compression_by_kind": _empty_compression_by_kind(),
        "cache_hits": 0,
        "cache_tokens_saved": 0,
        "tier0_runs": 0,
        "local_proxy_tokens": 0,
        "cloud_proxy_tokens": 0,
        "proxy_offload_ratio": None,
    }


def collect_repo_metrics(root: Path, local_providers: set[str] | None = None) -> dict[str, object]:
    """Read repo-local telemetry in a single SQLite pass without creating missing DB files."""
    if not db_path(root).exists():
        return _zero_repo_metrics()
    local_set = local_providers if local_providers is not None else {"local"}
    with connect(root) as conn:
        req_rows = conn.execute(
            "SELECT COALESCE(provider, '') AS provider,"
            " COALESCE(SUM(prompt_tokens + completion_tokens), 0) AS toks"
            " FROM request_log WHERE status = 200 GROUP BY provider"
        ).fetchall()
        comp_row = conn.execute(
            "SELECT COUNT(*) AS runs,"
            " COALESCE(SUM(CASE WHEN raw_est_tokens > 0 THEN net_tokens_saved ELSE 0 END), 0) AS net_saved,"
            " COALESCE(SUM(CASE WHEN raw_est_tokens = 0 THEN prompt_tokens + eval_tokens ELSE 0 END), 0) AS legacy_tok,"
            " COALESCE(SUM(prompt_tokens + eval_tokens), 0) AS compute_tok"
            " FROM compression_runs WHERE status = 'ok'"
        ).fetchone()
        kind_rows = conn.execute(
            "SELECT kind, COUNT(*) AS runs,"
            " COALESCE(SUM(CASE WHEN raw_est_tokens > 0 THEN net_tokens_saved ELSE 0 END), 0) AS net_saved"
            " FROM compression_runs WHERE status = 'ok' GROUP BY kind"
        ).fetchall()
        daily_row = conn.execute(
            "SELECT COALESCE(SUM(cache_hits), 0) AS cache_hits,"
            " COALESCE(SUM(cache_tokens_saved), 0) AS cache_saved,"
            " COALESCE(SUM(tier0_runs), 0) AS tier0_runs"
            " FROM savings_daily"
        ).fetchone()

    by_kind = _empty_compression_by_kind()
    for row in kind_rows:
        kind = str(row["kind"] or "").strip()
        if kind:
            by_kind[kind] = {"runs": int(row["runs"]), "net_tokens_saved": int(row["net_saved"])}

    local_proxy = sum(int(r["toks"]) for r in req_rows if str(r["provider"]) in local_set)
    total_proxy = sum(int(r["toks"]) for r in req_rows)
    cloud_proxy = max(0, total_proxy - local_proxy)
    return {
        "compression_runs": int(comp_row["runs"]) if comp_row else 0,
        "compression_net_tokens_saved": int(comp_row["net_saved"]) if comp_row else 0,
        "compression_legacy_tokens": int(comp_row["legacy_tok"]) if comp_row else 0,
        "compression_local_compute_tokens": int(comp_row["compute_tok"]) if comp_row else 0,
        "compression_by_kind": by_kind,
        "cache_hits": int(daily_row["cache_hits"]) if daily_row else 0,
        "cache_tokens_saved": int(daily_row["cache_saved"]) if daily_row else 0,
        "tier0_runs": int(daily_row["tier0_runs"]) if daily_row else 0,
        "local_proxy_tokens": local_proxy,
        "cloud_proxy_tokens": cloud_proxy,
        "proxy_offload_ratio": round(local_proxy / total_proxy, 3) if total_proxy > 0 else None,
    }


def roi_summary(root: Path) -> str | None:
    """One-line ROI string for `ai-wrap status`, or None if no successful runs."""
    try:
        snap = collect_repo_metrics(root)
    except sqlite3.Error:
        return None
    runs = int(snap["compression_runs"] or 0)
    if runs == 0:
        return None
    tokens = int(snap["compression_net_tokens_saved"] or 0) + int(snap["compression_legacy_tokens"] or 0)
    return f"{runs} run(s) · {tokens:,} tokens kept local (cloud cost: $0)"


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


def _resolve_local_flag(provider: str, is_local: bool | None, local_providers: set[str] | None) -> bool:
    if is_local is not None:
        return bool(is_local)
    if local_providers is not None:
        return provider in local_providers
    try:
        return provider in local_provider_names(load_global_config())
    except ConfigError:
        return provider == "local"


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
    is_local: bool | None = None,
    subscription: str = "",
    client_tag: str = "",
    est_cost_usd: float = 0.0,
    local_providers: set[str] | None = None,
) -> None:
    """Log one upstream attempt and charge global rolling quota on cloud HTTP 200."""
    if telemetry_disabled():
        return
    now_iso = datetime.now(UTC).isoformat()
    local_flag = _resolve_local_flag(provider, is_local, local_providers)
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
            total_tok = prompt_tokens + completion_tokens
            _bump_daily(
                conn,
                day=now_iso[:10],
                local_tokens=total_tok if local_flag else 0,
                cloud_tokens=0 if local_flag else total_tok,
            )
    if status == 200 and not local_flag:
        with connect_global() as gconn:
            gconn.execute(
                "INSERT INTO quota_events"
                " (ts, provider, prompt_tokens, completion_tokens, project, subscription, model, client_tag,"
                " est_cost_usd, source) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    now_iso,
                    provider,
                    prompt_tokens,
                    completion_tokens,
                    root.name,
                    subscription,
                    model,
                    client_tag[:40],
                    float(est_cost_usd),
                    "proxy",
                ),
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
    """Max of request/token utilization vs. caps; 0.0 when local or uncapped."""
    if provider == "local" or is_local_adapter(cfg.adapter):
        return 0.0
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


def list_active_cooldowns() -> list[dict[str, str]]:
    """Return all currently active cooldowns from ~/.ai-wrap/telemetry.db."""
    if not global_db_path().exists():
        return []
    now_iso = datetime.now(UTC).isoformat()
    with connect_global() as gconn:
        rows = gconn.execute(
            "SELECT provider, until, COALESCE(reason, '') AS reason FROM cooldowns WHERE until > ? ORDER BY until ASC",
            (now_iso,),
        ).fetchall()
    return [{"provider": str(r["provider"]), "until": str(r["until"]), "reason": str(r["reason"])} for r in rows]


def record_rate_limit_snapshot(
    provider: str,
    *,
    remaining_requests: int | None = None,
    limit_requests: int | None = None,
    remaining_tokens: int | None = None,
    limit_tokens: int | None = None,
    reset_at: str = "",
) -> None:
    """Persist the latest upstream rate-limit header snapshot for a provider."""
    with connect_global() as gconn:
        gconn.execute(
            "INSERT INTO rate_limit_snapshots"
            " (provider, ts, remaining_requests, limit_requests, remaining_tokens, limit_tokens, reset_at)"
            " VALUES (?,?,?,?,?,?,?)"
            " ON CONFLICT(provider) DO UPDATE SET"
            " ts = excluded.ts,"
            " remaining_requests = COALESCE(excluded.remaining_requests, rate_limit_snapshots.remaining_requests),"
            " limit_requests = COALESCE(excluded.limit_requests, rate_limit_snapshots.limit_requests),"
            " remaining_tokens = COALESCE(excluded.remaining_tokens, rate_limit_snapshots.remaining_tokens),"
            " limit_tokens = COALESCE(excluded.limit_tokens, rate_limit_snapshots.limit_tokens),"
            " reset_at = CASE WHEN excluded.reset_at != '' THEN excluded.reset_at"
            " ELSE rate_limit_snapshots.reset_at END",
            (
                provider,
                datetime.now(UTC).isoformat(),
                remaining_requests,
                limit_requests,
                remaining_tokens,
                limit_tokens,
                reset_at[:64],
            ),
        )


def get_rate_limit_snapshots() -> dict[str, dict]:
    if not global_db_path().exists():
        return {}
    with connect_global() as gconn:
        rows = gconn.execute(
            "SELECT provider, ts, remaining_requests, limit_requests, remaining_tokens, limit_tokens, reset_at"
            " FROM rate_limit_snapshots ORDER BY provider"
        ).fetchall()
    return {str(r["provider"]): dict(r) for r in rows}


def record_handoff_checkpoint(
    root: Path,
    *,
    head_sha: str,
    branch: str,
    objective: str,
    next_action: str,
    state_json: str,
    handoff_md: str,
    trigger: str = "update",
    max_keep: int = 50,
) -> int:
    """Store a lightweight handoff checkpoint and prune older snapshots beyond max_keep."""
    with connect(root) as conn:
        cur = conn.execute(
            "INSERT INTO handoff_checkpoints"
            " (ts, head_sha, branch, objective, next_action, trigger, state_json, handoff_md)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (
                datetime.now(UTC).isoformat(),
                head_sha,
                branch,
                objective,
                next_action,
                trigger,
                state_json,
                handoff_md,
            ),
        )
        row_id = int(cur.lastrowid or 0)
        if max_keep > 0:
            conn.execute(
                "DELETE FROM handoff_checkpoints WHERE id NOT IN"
                " (SELECT id FROM handoff_checkpoints ORDER BY id DESC LIMIT ?)",
                (max_keep,),
            )
        return row_id
