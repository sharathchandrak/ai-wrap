"""Shared local status/offload/ROI aggregation.

Single source for MCP ``get_status``, the dashboard ``/api/status`` endpoint,
CLI ``status``, and IDE extensions. Local data only; zero network or subprocess calls.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from aiorch import __version__
from aiorch.cache.semantic import cache_db_path, cache_stats, prefix_scheme_for_model
from aiorch.compress.backend import build_capabilities, canonical_model_id
from aiorch.compress.service import resolve_active_profile
from aiorch.config import (
    GlobalConfig,
    ModelProfile,
    is_local_adapter,
    load_global_config,
    local_provider_names,
    resolve_embed_runtime,
    resolve_ollama_url,
    resolve_runtime_url,
)
from aiorch.state import gitinfo
from aiorch.state.brief import load_last_verification
from aiorch.state.context_budget import analyze_context_budget
from aiorch.state.store import LOCAL_DIR, StateError, context_dir, load_state
from aiorch.state.warm_context import warm_context_summary
from aiorch.telemetry.db import (
    collect_repo_metrics,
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


def _project_roi(snap: dict[str, object], cost_per_mtok: float) -> dict:
    local = int(snap["local_proxy_tokens"] or 0)
    cloud = int(snap["cloud_proxy_tokens"] or 0)
    comp_net = int(snap["compression_net_tokens_saved"] or 0)
    comp_legacy = int(snap["compression_legacy_tokens"] or 0)
    cache_hits = int(snap["cache_hits"] or 0)
    cache_saved = int(snap["cache_tokens_saved"] or 0)
    ratio = snap["proxy_offload_ratio"]
    kept_out = comp_net + cache_saved + local
    return {
        "local_tokens": local,
        "cloud_tokens": cloud,
        "offload_ratio": float(ratio) if ratio is not None else 0.0,
        "compression_tokens": comp_net + comp_legacy,
        "cache_hits": cache_hits,
        "cache_tokens_saved": cache_saved,
        "est_cost_saved_usd": round((kept_out + comp_legacy) / 1_000_000 * cost_per_mtok, 4),
    }


def roi_metrics(root: Path, cost_per_mtok: float = 3.0, *, local_providers: set[str] | None = None) -> dict:
    """Offload ratio + token/cost savings (canonical projection compatible with legacy clients)."""
    snap = collect_repo_metrics(root, local_providers=local_providers)
    return _project_roi(snap, cost_per_mtok)


def _read_cache_summary(root: Path, cfg: GlobalConfig) -> dict[str, int]:
    zero = {"entries": 0, "fresh_entries": 0, "scoped_entries": 0, "stale_entries": 0}
    if not cache_db_path(root).exists():
        return zero
    try:
        stats = cache_stats(root, cfg=cfg)
    except (sqlite3.Error, OSError, ValueError):
        return zero
    return {
        "entries": int(stats["entries"]),
        "fresh_entries": int(stats["fresh_entries"]),
        "scoped_entries": int(stats["scoped_entries"]),
        "stale_entries": int(stats["stale_entries"]),
    }


def _build_offload_block(snap: dict[str, object], usage_24h: dict, cache_summary: dict[str, int]) -> dict[str, object]:
    comp_net = int(snap["compression_net_tokens_saved"] or 0)
    cache_saved = int(snap["cache_tokens_saved"] or 0)
    local_proxy = int(snap["local_proxy_tokens"] or 0)
    totals = usage_24h["totals"]
    cloud_tracked = bool(
        int(totals.get("requests") or 0) > 0
        or int(totals.get("total_tokens") or 0) > 0
        or float(totals.get("est_cost_usd") or 0.0) > 0.0
    )
    return {
        "repo": {
            "tokens_kept_out_of_cloud": comp_net + cache_saved + local_proxy,
            "compression_runs": int(snap["compression_runs"] or 0),
            "compression_net_tokens_saved": comp_net,
            "compression_local_compute_tokens": int(snap["compression_local_compute_tokens"] or 0),
            "compression_by_kind": snap["compression_by_kind"],
            "tier0_runs": int(snap["tier0_runs"] or 0),
            "cache_hits": int(snap["cache_hits"] or 0),
            "cache_tokens_saved": cache_saved,
            "cache": cache_summary,
            "local_proxy_tokens": local_proxy,
            "cloud_proxy_tokens": int(snap["cloud_proxy_tokens"] or 0),
            "proxy_offload_ratio": snap["proxy_offload_ratio"],
        },
        "global": {
            "cloud_tracked": cloud_tracked,
            "cloud_24h_tokens": int(totals.get("total_tokens") or 0),
            "cloud_24h_requests": int(totals.get("requests") or 0),
            "cloud_24h_cost_usd": float(totals.get("est_cost_usd") or 0.0),
            "cloud_sources": list(usage_24h.get("sources") or []),
        },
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
                "SELECT ts, kind, model, status, prompt_tokens, eval_tokens, ttft_ms, total_ms,"
                " mode, fidelity_status, raw_est_tokens, emitted_est_tokens, net_tokens_saved"
                " FROM compression_runs ORDER BY id DESC LIMIT 5"
            )
        ]
    return {"requests": requests, "compressions": compressions}


def _read_hook_receipt(root: Path) -> dict | None:
    path = context_dir(root) / LOCAL_DIR / "last_hook.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def _build_providers(root: Path, cfg: GlobalConfig, coder_model: str, active_cooldowns: list[dict]) -> dict[str, dict]:
    providers: dict[str, dict] = {}
    for name, p in cfg.providers.items():
        if is_local_adapter(p.adapter):
            ratio, requests, tokens = 0.0, 0, 0
        else:
            requests, tokens = window_usage(root, name)
            ratio = round(usage_ratio(root, name, p), 3)
        providers[name] = {
            "model": p.model,
            "cooldown_until": get_cooldown(root, name),
            "usage_ratio": ratio,
            "caps": {"hourly_requests": p.hourly_request_cap, "hourly_tokens": p.hourly_token_cap},
            "window": {"requests": requests, "tokens": tokens},
        }
    if cfg.local_runtime.backend != "none":
        providers["local"] = {
            "model": coder_model,
            "cooldown_until": get_cooldown(root, "local"),
            "usage_ratio": 0.0,
            "caps": {"hourly_requests": 0, "hourly_tokens": 0},
        }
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
    return providers


def _build_handoff(root: Path) -> dict | None:
    try:
        state = load_state(root)
        commits = gitinfo.commits_since(root, state.head_sha) if gitinfo.is_git_repo(root) else []
        active_provider = get_runtime_state(root, "active_provider") or state.active_provider
        return {
            "objective": state.current_objective,
            "next_action": state.next_action,
            "active_provider": active_provider,
            "stale_commits": len(commits),
            "branch": state.branch,
            "head_sha": state.head_sha[:7] if state.head_sha else "",
            "guardrails": list(state.guardrails),
            "known_issues": list(state.known_issues),
            "active_working_set": [{"path": w.path, "purpose": w.purpose} for w in state.active_working_set],
            "last_verification": load_last_verification(root),
            "hook_receipt": _read_hook_receipt(root),
            "warm_context": warm_context_summary(root, fallback_head_sha=state.head_sha or ""),
        }
    except StateError:
        return None


def _models_summary(cfg: GlobalConfig, profile_name: str, profile: ModelProfile, profile_source: str) -> dict:
    embed_spec = resolve_embed_runtime(cfg)
    if embed_spec is None:
        cache_partition = {"model": "exact_only", "prefix_scheme": "exact_only"}
        embed_backend = "disabled"
        embed_base_url = ""
    else:
        embed_backend, embed_base_url, _ = embed_spec
        cache_partition = {
            "model": canonical_model_id(profile.embed_model, embed_backend),
            "prefix_scheme": prefix_scheme_for_model(profile.embed_model),
        }
    return {
        "active_profile": profile_name,
        "profile_source": profile_source,
        "router": profile.router,
        "coder": profile.coder,
        "heavy": profile.heavy,
        "embed_model": profile.embed_model,
        "ollama_base_url": resolve_ollama_url(cfg),
        "backend": cfg.local_runtime.backend,
        "base_url": resolve_runtime_url(cfg),
        "embed_backend": embed_backend,
        "embed_base_url": embed_base_url,
        "capabilities": build_capabilities(cfg).to_dict(),
        "cache_partition": cache_partition,
    }


def status_report(
    root: Path,
    cfg: GlobalConfig | None = None,
    *,
    profile_override: str | None = None,
) -> dict:
    cfg = cfg or load_global_config()
    local_providers = local_provider_names(cfg)
    profile_name, profile, profile_source = resolve_active_profile(
        root, global_cfg=cfg, profile_override=profile_override
    )
    active_cooldowns = list_active_cooldowns()
    providers = _build_providers(root, cfg, profile.coder, active_cooldowns)
    snap = collect_repo_metrics(root, local_providers=local_providers)
    cache_summary = _read_cache_summary(root, cfg)
    usage_24h = usage_report(root, cfg=cfg, since="24h")
    ctx_budget = analyze_context_budget(root)
    return {
        "version": __version__,
        "preset": cfg.routing.preset,
        "failover_threshold": cfg.routing.failover_threshold,
        "providers": providers,
        "active_cooldowns": active_cooldowns,
        "roi": _project_roi(snap, cfg.dashboard.cost_per_mtok),
        "offload": _build_offload_block(snap, usage_24h, cache_summary),
        "models": _models_summary(cfg, profile_name, profile, profile_source),
        "proxy": {
            "has_cloud_providers": any(not is_local_adapter(p.adapter) for p in cfg.providers.values()),
        },
        "setup": {
            "shell_guard": bool(cfg.setup.shell_guard),
        },
        "daily_savings": daily_savings(root),
        "recent": recent_activity(root),
        "handoff": _build_handoff(root),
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
            "warnings": list(ctx_budget["warnings"]),
            "warning_details": list(ctx_budget["warning_details"]),
            "largest_items": [
                {
                    "name": str(item["name"]),
                    "category": str(item["category"]),
                    "tokens": int(item["tokens"]),
                }
                for item in ctx_budget["largest_items"][:3]
            ],
        },
    }
