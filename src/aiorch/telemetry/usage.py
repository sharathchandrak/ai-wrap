"""Multi-window quota, spend, runaway-loop, and local subscription metadata monitor (D5-safe)."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

from aiorch.config import (
    GlobalConfig,
    ProviderConfig,
    SubscriptionConfig,
    is_local_adapter,
    load_global_config,
    local_provider_names,
)
from aiorch.telemetry.db import (
    connect as connect_repo_db,
)
from aiorch.telemetry.db import (
    connect_global,
    get_rate_limit_snapshots,
    global_db_path,
)
from aiorch.telemetry.db import (
    db_path as repo_db_path,
)

# Approximate USD per 1M tokens (input, output). Local/Ollama models price at $0.
MODEL_PRICING_PER_MTOK: dict[str, tuple[float, float]] = {
    "claude-opus-4": (15.0, 75.0),
    "claude-sonnet-4": (3.0, 15.0),
    "claude-3-7-sonnet": (3.0, 15.0),
    "claude-3-5-sonnet": (3.0, 15.0),
    "claude-3-5-haiku": (0.8, 4.0),
    "claude-haiku-4": (0.8, 4.0),
    "gemini-2.5-pro": (1.25, 10.0),
    "gemini-2.5-flash": (0.15, 0.60),
    "gemini-2.0-flash": (0.10, 0.40),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.5, 10.0),
    "gpt-4.1": (2.0, 8.0),
    "o3": (2.0, 8.0),
    "o4-mini": (1.1, 4.4),
}

_SINCE_RE = re.compile(r"^(\d+)([mhd])$")
_GROUP_COLUMNS = {
    "provider": "provider",
    "project": "CASE WHEN project = '' THEN '(unattributed)' ELSE project END",
    "subscription": "CASE WHEN subscription = '' THEN provider ELSE subscription END",
    "model": "CASE WHEN model = '' THEN '(unknown)' ELSE model END",
    "client": "CASE WHEN client_tag = '' THEN '(default)' ELSE client_tag END",
}


def parse_since(spec: str) -> datetime:
    """Parse ``1h``, ``5h``, ``24h``, ``7d``, ``30d``, ``15m``, or ``all`` into a UTC datetime."""
    clean = spec.strip().lower()
    if clean == "all":
        return datetime(1970, 1, 1, tzinfo=UTC)
    match = _SINCE_RE.match(clean)
    if not match:
        raise ValueError(f"Invalid time window '{spec}'. Expected 15m, 1h, 5h, 24h, 7d, 30d, or all.")
    qty = int(match.group(1))
    unit = match.group(2)
    delta = timedelta(minutes=qty) if unit == "m" else (timedelta(hours=qty) if unit == "h" else timedelta(days=qty))
    return datetime.now(UTC) - delta


def _pricing_for_model(model: str) -> tuple[float, float]:
    low = model.strip().lower()
    for prefix, rates in MODEL_PRICING_PER_MTOK.items():
        if low.startswith(prefix):
            return rates
    return (0.0, 0.0)


def estimate_cost_usd(
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    *,
    provider_cfg: ProviderConfig | None = None,
    is_local: bool = False,
) -> float:
    """Estimate USD cost using provider overrides or built-in model pricing table."""
    if is_local:
        return 0.0
    in_rate, out_rate = _pricing_for_model(model)
    if provider_cfg is not None:
        if is_local_adapter(provider_cfg.adapter):
            return 0.0
        if provider_cfg.input_cost_per_mtok > 0:
            in_rate = provider_cfg.input_cost_per_mtok
        if provider_cfg.output_cost_per_mtok > 0:
            out_rate = provider_cfg.output_cost_per_mtok
    cost = (max(0, prompt_tokens) * in_rate + max(0, completion_tokens) * out_rate) / 1_000_000.0
    return round(cost, 6)


def log_manual_usage(
    subscription: str,
    *,
    tokens: int = 0,
    cost_usd: float = 0.0,
    project: str = "",
    model: str = "",
    provider: str = "",
) -> int:
    """Record a manual subscription/credit check-in (zero cloud calls, D5-safe)."""
    sub = subscription.strip()
    if not sub:
        raise ValueError("subscription name is required")
    if tokens < 0 or cost_usd < 0:
        raise ValueError("tokens and cost_usd must be non-negative")
    prov = provider.strip() or sub
    with connect_global() as gconn:
        cur = gconn.execute(
            "INSERT INTO quota_events"
            " (ts, provider, prompt_tokens, completion_tokens, project, subscription, model, client_tag,"
            " est_cost_usd, source) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                datetime.now(UTC).isoformat(),
                prov,
                int(tokens),
                0,
                project.strip(),
                sub,
                model.strip(),
                "manual",
                float(cost_usd),
                "manual",
            ),
        )
        return int(cur.lastrowid or 0)


def _extract_claude_line(raw: str, path: Path, line_no: int) -> tuple[str, dict] | None:
    if not raw.strip():
        return None
    try:
        obj = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    msg = obj.get("message")
    if not isinstance(msg, dict):
        return None
    usage = msg.get("usage")
    if not isinstance(usage, dict):
        return None

    in_tok = (
        int(usage.get("input_tokens") or 0)
        + int(usage.get("cache_read_input_tokens") or 0)
        + int(usage.get("cache_creation_input_tokens") or 0)
    )
    out_tok = int(usage.get("output_tokens") or 0)
    if in_tok + out_tok <= 0:
        return None

    ts = str(obj.get("timestamp") or datetime.now(UTC).isoformat())
    model = str(msg.get("model") or "claude")
    cwd = str(obj.get("cwd") or "")
    project = Path(cwd).name if cwd else path.parent.name
    event_id = str(msg.get("id") or obj.get("uuid") or "")
    if not event_id:
        event_id = hashlib.sha1(f"{path}:{line_no}:{ts}:{in_tok}:{out_tok}".encode()).hexdigest()
    return event_id, {
        "ts": ts,
        "project": project,
        "model": model,
        "prompt_tokens": in_tok,
        "completion_tokens": out_tok,
        "est_cost_usd": estimate_cost_usd(model, in_tok, out_tok),
    }


def _import_claude_file(gconn, jsonl_path: Path) -> tuple[int, int]:
    events = 0
    tokens = 0
    with jsonl_path.open("r", encoding="utf-8", errors="replace") as fh:
        for idx, line in enumerate(fh, start=1):
            parsed = _extract_claude_line(line, jsonl_path, idx)
            if parsed is None:
                continue
            event_id, meta = parsed
            cur = gconn.execute(
                "INSERT OR IGNORE INTO usage_imports (source, event_id) VALUES (?, ?)",
                ("claude_code", event_id),
            )
            if cur.rowcount == 0:
                continue
            gconn.execute(
                "INSERT INTO quota_events"
                " (ts, provider, prompt_tokens, completion_tokens, project, subscription, model, client_tag,"
                " est_cost_usd, source) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    meta["ts"],
                    "claude",
                    meta["prompt_tokens"],
                    meta["completion_tokens"],
                    meta["project"],
                    "claude_code",
                    meta["model"],
                    "claude-code",
                    meta["est_cost_usd"],
                    "claude_code",
                ),
            )
            events += 1
            tokens += meta["prompt_tokens"] + meta["completion_tokens"]
    return events, tokens


def sync_claude_code_usage(claude_dir: Path | None = None) -> dict:
    """Read-only metadata scan of local Claude Code JSONL usage logs (never stores prompts)."""
    base = (claude_dir or (Path.home() / ".claude")) / "projects"
    if not base.is_dir():
        return {"files_scanned": 0, "events_imported": 0, "tokens_imported": 0}
    files = sorted(base.rglob("*.jsonl"))
    total_events = 0
    total_tokens = 0
    with connect_global() as gconn:
        for path in files:
            ev, tok = _import_claude_file(gconn, path)
            total_events += ev
            total_tokens += tok
    return {"files_scanned": len(files), "events_imported": total_events, "tokens_imported": total_tokens}


def _local_provider_filter(cfg: GlobalConfig) -> tuple[str, list[object]]:
    excluded = sorted(local_provider_names(cfg))
    placeholders = ",".join("?" for _ in excluded)
    return f"provider NOT IN ({placeholders})", list(excluded)


def detect_runaway_loops(
    *,
    window_minutes: int = 5,
    req_threshold: int = 30,
    token_threshold: int = 150_000,
    cfg: GlobalConfig | None = None,
) -> list[dict]:
    """Flag rapid-fire request/token bursts that indicate an agent/subagent retry loop."""
    if not global_db_path().exists():
        return []
    active_cfg = cfg or load_global_config()
    filt_sql, filt_params = _local_provider_filter(active_cfg)
    cutoff = (datetime.now(UTC) - timedelta(minutes=window_minutes)).isoformat()
    with connect_global() as gconn:
        rows = gconn.execute(
            "SELECT project, provider, client_tag, COUNT(*) AS requests,"
            " COALESCE(SUM(prompt_tokens + completion_tokens), 0) AS total_tokens,"
            " COALESCE(SUM(est_cost_usd), 0.0) AS est_cost_usd"
            f" FROM quota_events WHERE ts >= ? AND {filt_sql}"
            " GROUP BY project, provider, client_tag"
            " HAVING requests >= ? OR total_tokens >= ?"
            " ORDER BY total_tokens DESC",
            (cutoff, *filt_params, req_threshold, token_threshold),
        ).fetchall()
    return [
        {
            "project": str(r["project"] or "(unattributed)"),
            "provider": str(r["provider"]),
            "client_tag": str(r["client_tag"] or "(default)"),
            "window_minutes": window_minutes,
            "requests": int(r["requests"]),
            "total_tokens": int(r["total_tokens"]),
            "est_cost_usd": round(float(r["est_cost_usd"]), 4),
        }
        for r in rows
    ]


def _billing_cycle_start(reset_day: int, now: datetime) -> datetime:
    day = min(max(1, reset_day), 28)
    candidate = now.replace(day=day, hour=0, minute=0, second=0, microsecond=0)
    if candidate <= now:
        return candidate
    if now.month == 1:
        return candidate.replace(year=now.year - 1, month=12)
    return candidate.replace(month=now.month - 1)


def _query_window_sum(gconn, match_clause: str, params: list[object], cutoff_iso: str) -> tuple[int, int, float]:
    row = gconn.execute(
        "SELECT COUNT(*) AS reqs,"
        " COALESCE(SUM(prompt_tokens + completion_tokens), 0) AS toks,"
        " COALESCE(SUM(est_cost_usd), 0.0) AS cost"
        f" FROM quota_events WHERE ts >= ? AND ({match_clause})",
        [cutoff_iso, *params],
    ).fetchone()
    return int(row["reqs"]), int(row["toks"]), float(row["cost"])


def _append_window(
    items: list[dict],
    *,
    name: str,
    window: str,
    unit: str,
    used: float,
    cap: float,
    reset_hint: str,
) -> None:
    if cap <= 0:
        return
    ratio = round(used / cap, 3)
    items.append(
        {
            "name": name,
            "window": window,
            "unit": unit,
            "used": round(used, 4) if unit == "usd" else int(used),
            "cap": round(cap, 4) if unit == "usd" else int(cap),
            "ratio": ratio,
            "reset_hint": reset_hint,
        }
    )


def _subscription_windows(
    gconn, sub_name: str, sub: SubscriptionConfig, now: datetime, cfg: GlobalConfig
) -> list[dict]:
    providers = sorted({*sub.providers, sub_name})
    placeholders = ",".join("?" for _ in providers)
    filt_sql, filt_params = _local_provider_filter(cfg)
    clause = f"(subscription = ? OR provider IN ({placeholders})) AND {filt_sql}"
    params: list[object] = [sub_name, *providers, *filt_params]
    out: list[dict] = []

    if sub.window_1h_tokens > 0 or sub.window_1h_requests > 0:
        r1, t1, _ = _query_window_sum(gconn, clause, params, (now - timedelta(hours=1)).isoformat())
        _append_window(
            out, name=sub_name, window="1h", unit="tokens", used=t1, cap=sub.window_1h_tokens, reset_hint="rolling 1h"
        )
        _append_window(
            out,
            name=sub_name,
            window="1h",
            unit="requests",
            used=r1,
            cap=sub.window_1h_requests,
            reset_hint="rolling 1h",
        )
    if sub.window_5h_tokens > 0 or sub.window_5h_requests > 0:
        r5, t5, _ = _query_window_sum(gconn, clause, params, (now - timedelta(hours=5)).isoformat())
        _append_window(
            out, name=sub_name, window="5h", unit="tokens", used=t5, cap=sub.window_5h_tokens, reset_hint="rolling 5h"
        )
        _append_window(
            out,
            name=sub_name,
            window="5h",
            unit="requests",
            used=r5,
            cap=sub.window_5h_requests,
            reset_hint="rolling 5h",
        )
    if sub.daily_tokens > 0 or sub.daily_usd > 0:
        _, td, cd = _query_window_sum(gconn, clause, params, (now - timedelta(hours=24)).isoformat())
        _append_window(
            out, name=sub_name, window="24h", unit="tokens", used=td, cap=sub.daily_tokens, reset_hint="rolling 24h"
        )
        _append_window(
            out, name=sub_name, window="24h", unit="usd", used=cd, cap=sub.daily_usd, reset_hint="rolling 24h"
        )
    if sub.weekly_tokens > 0:
        _, tw, _ = _query_window_sum(gconn, clause, params, (now - timedelta(days=7)).isoformat())
        _append_window(
            out, name=sub_name, window="7d", unit="tokens", used=tw, cap=sub.weekly_tokens, reset_hint="rolling 7d"
        )
    if sub.monthly_budget_usd > 0:
        cycle_start = _billing_cycle_start(sub.reset_day, now)
        _, _, cm = _query_window_sum(gconn, clause, params, cycle_start.isoformat())
        _append_window(
            out,
            name=sub_name,
            window="monthly",
            unit="usd",
            used=cm,
            cap=sub.monthly_budget_usd,
            reset_hint=f"day {sub.reset_day}",
        )
    return out


def _provider_1h_windows(gconn, cfg: GlobalConfig, now: datetime) -> list[dict]:
    out: list[dict] = []
    cutoff = (now - timedelta(hours=1)).isoformat()
    for name, p in cfg.providers.items():
        if is_local_adapter(p.adapter) or (p.hourly_token_cap <= 0 and p.hourly_request_cap <= 0):
            continue
        reqs, toks, _ = _query_window_sum(gconn, "provider = ?", [name], cutoff)
        _append_window(
            out, name=name, window="1h", unit="tokens", used=toks, cap=p.hourly_token_cap, reset_hint="rolling 1h"
        )
        _append_window(
            out, name=name, window="1h", unit="requests", used=reqs, cap=p.hourly_request_cap, reset_hint="rolling 1h"
        )
    return out


def _repo_local_usage(
    root: Path,
    cutoff: str,
    group_by: str,
    cfg: GlobalConfig,
) -> tuple[dict, list[dict]]:
    empty_totals = {"requests": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "est_cost_usd": 0.0}
    local_names = sorted(local_provider_names(cfg))
    if not local_names or not repo_db_path(root).is_file():
        return empty_totals, []
    placeholders = ",".join("?" for _ in local_names)
    grp_map = {
        "provider": "provider",
        "model": "CASE WHEN model = '' THEN '(unknown)' ELSE model END",
        "project": "?",
        "subscription": "provider",
        "client": "'(default)'",
    }
    grp_expr = grp_map[group_by]
    extra_param: tuple[object, ...] = (root.name,) if group_by == "project" else ()
    params = (cutoff, *local_names)
    with connect_repo_db(root) as conn:
        tot_row = conn.execute(
            "SELECT COUNT(*) AS reqs,"
            " COALESCE(SUM(prompt_tokens), 0) AS p,"
            " COALESCE(SUM(completion_tokens), 0) AS c"
            f" FROM request_log WHERE ts >= ? AND status = 200 AND provider IN ({placeholders})",
            params,
        ).fetchone()
        rows = conn.execute(
            f"SELECT {grp_expr} AS grp, COUNT(*) AS reqs,"
            " COALESCE(SUM(prompt_tokens), 0) AS p,"
            " COALESCE(SUM(completion_tokens), 0) AS c"
            f" FROM request_log WHERE ts >= ? AND status = 200 AND provider IN ({placeholders})"
            f" GROUP BY {grp_expr}",
            (*extra_param, *params),
        ).fetchall()
    totals = {
        "requests": int(tot_row["reqs"]),
        "prompt_tokens": int(tot_row["p"]),
        "completion_tokens": int(tot_row["c"]),
        "total_tokens": int(tot_row["p"]) + int(tot_row["c"]),
        "est_cost_usd": 0.0,
    }
    breakdown = [
        {
            "key": str(r["grp"]),
            "requests": int(r["reqs"]),
            "prompt_tokens": int(r["p"]),
            "completion_tokens": int(r["c"]),
            "total_tokens": int(r["p"]) + int(r["c"]),
            "est_cost_usd": 0.0,
        }
        for r in rows
    ]
    return totals, breakdown


def _merge_usage(
    totals: dict,
    breakdown: list[dict],
    local_totals: dict,
    local_breakdown: list[dict],
) -> tuple[dict, list[dict]]:
    merged_totals = {
        "requests": totals["requests"] + local_totals["requests"],
        "prompt_tokens": totals["prompt_tokens"] + local_totals["prompt_tokens"],
        "completion_tokens": totals["completion_tokens"] + local_totals["completion_tokens"],
        "total_tokens": totals["total_tokens"] + local_totals["total_tokens"],
        "est_cost_usd": totals["est_cost_usd"],
    }
    by_key: dict[str, dict] = {row["key"]: dict(row) for row in breakdown}
    for row in local_breakdown:
        existing = by_key.get(row["key"])
        if existing is None:
            by_key[row["key"]] = dict(row)
        else:
            existing["requests"] += row["requests"]
            existing["prompt_tokens"] += row["prompt_tokens"]
            existing["completion_tokens"] += row["completion_tokens"]
            existing["total_tokens"] += row["total_tokens"]
    merged_breakdown = sorted(by_key.values(), key=lambda r: (r["total_tokens"], r["requests"]), reverse=True)
    return merged_totals, merged_breakdown


def usage_report(
    root: Path,
    *,
    cfg: GlobalConfig | None = None,
    group_by: str = "provider",
    since: str = "24h",
    include_local: bool = False,
) -> dict:
    """Aggregate multi-window usage, per-project/model/subscription spend, rate limits, and runaway alerts."""
    if group_by not in _GROUP_COLUMNS:
        valid = ", ".join(sorted(_GROUP_COLUMNS))
        raise ValueError(f"Unknown group_by '{group_by}'. Choose from: {valid}")
    cutoff = parse_since(since).isoformat()
    active_cfg = cfg or load_global_config()
    now = datetime.now(UTC)

    totals = {"requests": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "est_cost_usd": 0.0}
    breakdown: list[dict] = []
    sources: list[str] = []
    windows: list[dict] = []

    if global_db_path().exists():
        group_expr = _GROUP_COLUMNS[group_by]
        filt_sql, filt_params = _local_provider_filter(active_cfg)
        with connect_global() as gconn:
            tot_row = gconn.execute(
                "SELECT COUNT(*) AS reqs,"
                " COALESCE(SUM(prompt_tokens), 0) AS p,"
                " COALESCE(SUM(completion_tokens), 0) AS c,"
                " COALESCE(SUM(est_cost_usd), 0.0) AS usd"
                f" FROM quota_events WHERE ts >= ? AND {filt_sql}",
                (cutoff, *filt_params),
            ).fetchone()
            rows = gconn.execute(
                f"SELECT {group_expr} AS grp, COUNT(*) AS reqs,"
                " COALESCE(SUM(prompt_tokens), 0) AS p,"
                " COALESCE(SUM(completion_tokens), 0) AS c,"
                " COALESCE(SUM(est_cost_usd), 0.0) AS usd"
                f" FROM quota_events WHERE ts >= ? AND {filt_sql} GROUP BY {group_expr}"
                " ORDER BY (p + c) DESC, reqs DESC",
                (cutoff, *filt_params),
            ).fetchall()
            source_rows = gconn.execute(
                "SELECT DISTINCT COALESCE(NULLIF(source, ''), 'proxy') AS src"
                f" FROM quota_events WHERE ts >= ? AND {filt_sql} ORDER BY src",
                (cutoff, *filt_params),
            ).fetchall()

            windows = _provider_1h_windows(gconn, active_cfg, now)
            for sub_name, sub in active_cfg.subscriptions.items():
                windows.extend(_subscription_windows(gconn, sub_name, sub, now, active_cfg))

        totals = {
            "requests": int(tot_row["reqs"]),
            "prompt_tokens": int(tot_row["p"]),
            "completion_tokens": int(tot_row["c"]),
            "total_tokens": int(tot_row["p"]) + int(tot_row["c"]),
            "est_cost_usd": round(float(tot_row["usd"]), 4),
        }
        breakdown = [
            {
                "key": str(r["grp"]),
                "requests": int(r["reqs"]),
                "prompt_tokens": int(r["p"]),
                "completion_tokens": int(r["c"]),
                "total_tokens": int(r["p"]) + int(r["c"]),
                "est_cost_usd": round(float(r["usd"]), 4),
            }
            for r in rows
        ]
        sources = [str(r["src"]) for r in source_rows]

    if include_local:
        local_totals, local_breakdown = _repo_local_usage(root, cutoff, group_by, active_cfg)
        totals, breakdown = _merge_usage(totals, breakdown, local_totals, local_breakdown)
        if local_totals["requests"] > 0 and "local_proxy" not in sources:
            sources = sorted([*sources, "local_proxy"])

    return {
        "since": since,
        "group_by": group_by,
        "totals": totals,
        "breakdown": breakdown,
        "sources": sources,
        "windows": windows,
        "rate_limits": get_rate_limit_snapshots(),
        "runaway_alerts": detect_runaway_loops(cfg=active_cfg),
    }
