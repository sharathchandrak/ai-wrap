"""Shared local status/ROI aggregation.

Single source for MCP ``get_status``, the dashboard ``/api/status`` endpoint,
and (later) a status-bar extension. Local data only; no cloud calls.
"""

from __future__ import annotations

from pathlib import Path

from aiorch import __version__
from aiorch.config import GlobalConfig, load_global_config
from aiorch.state import gitinfo
from aiorch.state.brief import load_last_verification
from aiorch.state.context_budget import analyze_context_budget
from aiorch.state.store import StateError, load_state
from aiorch.telemetry.db import (
    connect,
    daily_savings,
    db_path,
    get_cooldown,
    get_runtime_state,
    list_active_cooldowns,
    usage_ratio,
    window_usage,
)
from aiorch.telemetry.usage import usage_report


def roi_metrics(
    root: Path, cost_per_mtok: float = 3.0, *, local_providers: set[str] | None = None
) -> dict:
    """Offload ratio + token/cost savings.

    ``est_cost_saved_usd`` treats locally-handled tokens as cloud tokens not
    spent, priced at ``cost_per_mtok`` per million (heuristic, configurable).
    """
    empty = {
        "local_tokens": 0,
        "cloud_tokens": 0,
        "offload_ratio": 0.0,
        "compression_tokens": 0,
        "cache_hits": 0,
        "cache_tokens_saved": 0,
        "est_cost_saved_usd": 0.0,
    }
    if not db_path(root).exists():
        return empty
    providers = sorted({"local"} | (local_providers or set()))
    placeholders = ",".join("?" for _ in providers)
    with connect(root) as conn:
        row = conn.execute(
            f"SELECT COALESCE(SUM(CASE WHEN provider IN ({placeholders})"
            " THEN prompt_tokens + completion_tokens ELSE 0 END), 0) AS local,"
            " COALESCE(SUM(prompt_tokens + completion_tokens), 0) AS total"
            " FROM request_log WHERE status = 200",
            providers,
        ).fetchone()
        crow = conn.execute(
            "SELECT COALESCE(SUM(prompt_tokens + eval_tokens), 0) AS t FROM compression_runs WHERE status = 'ok'"
        ).fetchone()
        drow = conn.execute(
            "SELECT COALESCE(SUM(cache_hits), 0) AS hits, COALESCE(SUM(cache_tokens_saved), 0) AS saved"
            " FROM savings_daily"
        ).fetchone()
    local = int(row["local"])
    total = int(row["total"])
    compression = int(crow["t"])
    cache_hits = int(drow["hits"])
    cache_saved = int(drow["saved"])
    return {
        "local_tokens": local,
        "cloud_tokens": total - local,
        "offload_ratio": round(local / total, 3) if total else 0.0,
        "compression_tokens": compression,
        "cache_hits": cache_hits,
        "cache_tokens_saved": cache_saved,
        "est_cost_saved_usd": round((local + compression + cache_saved) / 1_000_000 * cost_per_mtok, 4),
    }


def recent_activity(root: Path, limit: int = 10) -> dict:
    if not db_path(root).exists():
        return {"requests": [], "compressions": []}
    with connect(root) as conn:
        requests = [
            dict(r)
            for r in conn.execute(
                "SELECT ts, provider, model, tier, route_reason, status, failover_from,"
                " prompt_tokens, completion_tokens, latency_ms FROM request_log ORDER BY id DESC LIMIT ?",
                (limit,),
            )
        ]
        compressions = [
            dict(r)
            for r in conn.execute(
                "SELECT ts, kind, model, status, prompt_tokens, eval_tokens, ttft_ms, total_ms"
                " FROM compression_runs ORDER BY id DESC LIMIT 5"
            )
        ]
    return {"requests": requests, "compressions": compressions}


def status_report(root: Path, cfg: GlobalConfig | None = None) -> dict:
    cfg = cfg or load_global_config()
    providers: dict[str, dict] = {}
    local_providers: set[str] = {"local"}
    for name, p in cfg.providers.items():
        if p.adapter == "ollama":
            local_providers.add(name)
        requests, tokens = window_usage(root, name)
        providers[name] = {
            "model": p.model,
            "cooldown_until": get_cooldown(root, name),
            "usage_ratio": round(usage_ratio(root, name, p), 3),
            "caps": {"hourly_requests": p.hourly_request_cap, "hourly_tokens": p.hourly_token_cap},
            "window": {"requests": requests, "tokens": tokens},
        }
    providers["local"] = {
        "model": cfg.profile().coder,
        "cooldown_until": get_cooldown(root, "local"),
        "usage_ratio": 0.0,
        "caps": {"hourly_requests": 0, "hourly_tokens": 0},
    }
    active_cooldowns = list_active_cooldowns()
    for item in active_cooldowns:
        pname = item["provider"]
        if pname in providers:
            providers[pname]["cooldown_until"] = item["until"]
            if item["reason"]:
                providers[pname]["cooldown_reason"] = item["reason"]
        else:
            providers[pname] = {
                "model": "(subscription)",
                "cooldown_until": item["until"],
                "cooldown_reason": item["reason"],
                "usage_ratio": 0.0,
                "caps": {"hourly_requests": 0, "hourly_tokens": 0},
            }
    try:
        state = load_state(root)
        commits = gitinfo.commits_since(root, state.head_sha) if gitinfo.is_git_repo(root) else []
        active_provider = get_runtime_state(root, "active_provider") or state.active_provider
        handoff = {
            "objective": state.current_objective,
            "next_action": state.next_action,
            "active_provider": active_provider,
            "stale_commits": len(commits),
            "last_verification": load_last_verification(root),
        }
    except StateError:
        handoff = None
    usage_24h = usage_report(root, cfg=cfg, since="24h")
    ctx_budget = analyze_context_budget(root)
    return {
        "version": __version__,
        "preset": cfg.routing.preset,
        "failover_threshold": cfg.routing.failover_threshold,
        "providers": providers,
        "active_cooldowns": active_cooldowns,
        "roi": roi_metrics(root, cfg.dashboard.cost_per_mtok, local_providers=local_providers),
        "daily_savings": daily_savings(root),
        "recent": recent_activity(root),
        "handoff": handoff,
        "usage_summary": {
            "totals_24h": usage_24h["totals"],
            "windows": usage_24h["windows"],
            "runaway_alerts": len(usage_24h["runaway_alerts"]),
        },
        "context_budget": {
            "total_tokens": ctx_budget["total_tokens"],
            "window_tokens": ctx_budget["window_tokens"],
            "utilization_pct": ctx_budget["utilization_pct"],
            "warning_count": len(ctx_budget["warnings"]),
        },
    }
