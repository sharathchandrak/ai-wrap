"""MCP tools, resources, and prompts over .ai-context/ and telemetry (local-only, no cloud)."""

from __future__ import annotations

import importlib.resources
import json
import os
import re
import threading
from datetime import UTC, datetime
from pathlib import Path

from aiorch.cache.semantic import DEFAULT_CACHE_THRESHOLD, lookup_qa, store_qa
from aiorch.compress.diff_compressor import run_diff_compression
from aiorch.compress.filtering import normalize_related_files
from aiorch.compress.log_compressor import run_log_compression
from aiorch.compress.service import render_compression_output
from aiorch.config import VALID_PRESETS, atomic_write_text, set_global_preset
from aiorch.mcp.server import McpServer, PromptDef, ResourceDef, ToolDef, ToolResult
from aiorch.state import gitinfo
from aiorch.state.archive import next_decision_id
from aiorch.state.brief import build_handoff_prompt
from aiorch.state.context_budget import DEFAULT_CONTEXT_WINDOW, analyze_context_budget
from aiorch.state.ide_sync import SHIM_TARGETS, clean_ide_shims, ensure_default_shims, sync_ide_shims
from aiorch.state.repomap import DEFAULT_BUDGET_TOKENS, build_repo_map
from aiorch.state.schema import WorkingSetEntry
from aiorch.state.store import (
    ARCH_FILE,
    DECISIONS_FILE,
    StateError,
    context_dir,
    handoff_path,
    load_state,
    shim_lock,
    update_state,
)
from aiorch.state.tier0 import available_checks, run_check
from aiorch.status import status_report
from aiorch.system.models import probe_local_models, switch_profile_models
from aiorch.system.probe import probe_machine
from aiorch.system.wizard import build_doctor_checks
from aiorch.telemetry.db import clear_cooldown, set_cooldown
from aiorch.telemetry.history import query_history
from aiorch.telemetry.usage import usage_report

_DECISION_LOCK = threading.Lock()
_READONLY_ANNOTATIONS = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
_WRITE_ANNOTATIONS = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False}

APP_RESOURCE_URI = "ui://ai-wrap/status.html"
APP_MIME_TYPE = "text/html;profile=mcp-app"
_APP_ONLY_META = {"ui": {"visibility": ["app"]}}
_DASHBOARD_TOOL_META = {
    "ui": {"resourceUri": APP_RESOURCE_URI},
    "com.google.antigravity/ui": {
        "entrypoints": [
            {"type": "aux_pane", "title": "ai-wrap"},
            {"type": "global", "title": "ai-wrap"},
        ]
    },
}


def _text_file(root: Path, filename: str) -> str:
    path = context_dir(root) / filename
    return path.read_text(encoding="utf-8") if path.exists() else f"(missing {filename}; run `ai-wrap init`)"


def _handoff_report(root: Path) -> str:
    state = load_state(root)
    handoff = handoff_path(root).read_text(encoding="utf-8") if handoff_path(root).exists() else ""
    is_repo = gitinfo.is_git_repo(root)
    commits = gitinfo.commits_since(root, state.head_sha) if is_repo else []
    dirty = len(gitinfo.changed_files(root)) if is_repo else 0
    report = {
        "handoff_md": handoff,
        "session_state": state.model_dump(mode="json"),
        "staleness": {
            "commits_since_update": len(commits),
            "uncommitted_changes": dirty,
            "fresh": not commits,
        },
    }
    return json.dumps(report, indent=2, default=str)


def _apply_list_fields(state, args: dict, changed: list[str]) -> None:
    if "known_issues" in args:
        issues = args["known_issues"]
        if not isinstance(issues, list):
            raise ValueError("known_issues must be a list of strings")
        state.known_issues = [str(i) for i in issues]
        changed.append("known_issues")
    if "append_known_issues" in args:
        add_issues = args["append_known_issues"]
        if not isinstance(add_issues, list):
            raise ValueError("append_known_issues must be a list of strings")
        existing = set(state.known_issues)
        for item in add_issues:
            s = str(item).strip()
            if s and s not in existing:
                state.known_issues.append(s)
                existing.add(s)
        changed.append("known_issues")
    if "guardrails" in args:
        guardrails = args["guardrails"]
        if not isinstance(guardrails, list):
            raise ValueError("guardrails must be a list of strings")
        state.guardrails = [str(g) for g in guardrails]
        changed.append("guardrails")


def _apply_working_set(state, args: dict, changed: list[str]) -> None:
    if "active_working_set" not in args:
        return
    entries = args["active_working_set"]
    if not isinstance(entries, list):
        raise ValueError("active_working_set must be a list of objects")
    parsed_ws: list[WorkingSetEntry] = []
    for entry in entries:
        if not isinstance(entry, dict) or not str(entry.get("path", "")).strip():
            raise ValueError("Each active_working_set entry must be an object with non-empty 'path'")
        parsed_ws.append(WorkingSetEntry(path=str(entry["path"]).strip(), purpose=str(entry.get("purpose", ""))))
    state.active_working_set = parsed_ws
    changed.append("active_working_set")


def _apply_handoff_fields(state, args: dict) -> list[str]:
    """Set the fields given in `args` on `state`; returns their names."""
    changed: list[str] = []
    if args.get("objective") is not None:
        state.current_objective = str(args["objective"])
        changed.append("current_objective")
    if args.get("next_action") is not None:
        state.next_action = str(args["next_action"])
        changed.append("next_action")
    _apply_list_fields(state, args, changed)
    _apply_working_set(state, args, changed)
    return changed


def _update_handoff(root: Path, args: dict) -> str:
    """Agent-invoked update: only the provided fields change, then git facts refresh."""
    changed = _apply_handoff_fields(load_state(root), args)  # checks the arguments before taking the state lock
    if not changed:
        raise ValueError(
            "Provide at least one of: objective, next_action, known_issues,"
            " append_known_issues, guardrails, active_working_set"
        )
    append_commits = not bool(args.get("no_commits", False))
    result = update_state(root, lambda state: _apply_handoff_fields(state, args), append_commits=append_commits)
    return json.dumps({"updated": changed, "commits_appended": result.appended, "handoff": str(handoff_path(root))})


def _collapse_line(text: object) -> str:
    return " ".join(str(text or "").splitlines()).strip()


def _escape_headings(text: object) -> str:
    lines = str(text or "").splitlines()
    safe = [re.sub(r"^(#+)\s+(?=D-\d{4}\b)", r"\\\1 ", ln) for ln in lines]
    return "\n".join(safe).strip()


def _record_decision(root: Path, args: dict) -> str:
    ctx = context_dir(root)
    if not ctx.is_dir():
        raise StateError(f"No .ai-context/ directory in {root}. Run `ai-wrap init` first.")
    title = _collapse_line(args.get("title", ""))
    decision = _escape_headings(args.get("decision", ""))
    if not title or not decision:
        raise ValueError("Both 'title' and 'decision' are required")
    rationale = _escape_headings(args.get("rationale", "")) or "(not recorded)"
    consequences = _escape_headings(args.get("consequences", ""))
    status = _collapse_line(args.get("status", "accepted")) or "accepted"

    path = ctx / DECISIONS_FILE
    with _DECISION_LOCK:
        text = path.read_text(encoding="utf-8") if path.exists() else f"# Decisions — {root.name}\n"
        next_id = next_decision_id(ctx)
        lines = [
            f"## D-{next_id:04d} — {title}",
            "",
            f"- Date: {datetime.now(UTC):%Y-%m-%d}",
            f"- Status: {status}",
            f"- Decision: {decision}",
            f"- Rationale: {rationale}",
        ]
        if consequences:
            lines.append(f"- Consequences: {consequences}")
        entry = "\n".join(lines) + "\n"
        separator = "\n\n" if text.rstrip() else ""
        atomic_write_text(path, text.rstrip() + separator + entry)
    return json.dumps({"recorded": f"D-{next_id:04d}", "file": str(path)})


def _compress_diff(root: Path, args: dict) -> str:
    outcome = run_diff_compression(
        root,
        staged=bool(args.get("staged")),
        ref=args.get("ref") or None,
        deterministic=bool(args.get("deterministic", False)),
    )
    return render_compression_output(outcome)


def _compress_log(root: Path, args: dict) -> str:
    log_text = str(args.get("log_text", ""))
    outcome = run_log_compression(root, log_text, deterministic=bool(args.get("deterministic", False)))
    return render_compression_output(outcome)


def _run_tier0(root: Path, args: dict) -> str:
    check = str(args.get("check", "") or "").strip()
    if not check or check == "list":
        return json.dumps({"available": available_checks(root)}, indent=2)
    res = run_check(root, check, compress_on_fail=bool(args.get("compress_on_fail", False)))
    payload = {
        "name": res.name,
        "ok": res.ok,
        "returncode": res.returncode,
        "duration_ms": res.duration_ms,
        "output": res.output,
        "compressed_digest": res.compressed_digest,
        "notes": res.notes,
    }
    if res.capture_path is not None:
        payload["capture_path"] = res.capture_path
    return json.dumps(payload, indent=2)


def _cache_lookup(root: Path, args: dict) -> str:
    question = str(args.get("question", "")).strip()
    if not question:
        raise ValueError("'question' is required")
    threshold = float(args.get("threshold", DEFAULT_CACHE_THRESHOLD))
    namespace = str(args.get("namespace", "repo-qa") or "repo-qa")
    include_stale = bool(args.get("include_stale", True))
    match = lookup_qa(root, question, threshold=threshold, namespace=namespace, include_stale=include_stale)
    if match is None:
        return json.dumps({"hit": False})
    return json.dumps(
        {
            "hit": True,
            "id": match.id,
            "question": match.question,
            "answer": match.answer,
            "score": match.score,
            "head_sha": match.head_sha,
            "hits": match.hits,
            "match_type": match.match_type,
            "model": match.model,
            "related_files": match.related_files,
            "stale": match.stale,
            "stale_reason": match.stale_reason,
            "changed_files": match.changed_files,
            "stale_hint": match.stale_hint,
        },
        indent=2,
    )


def _cache_store(root: Path, args: dict) -> str:
    question = str(args.get("question", "")).strip()
    answer = str(args.get("answer", "")).strip()
    namespace = str(args.get("namespace", "repo-qa") or "repo-qa")
    raw_files = args.get("related_files")
    if raw_files is not None and not isinstance(raw_files, list):
        raise ValueError("related_files must be a list of strings")
    rel_list = [str(item) for item in raw_files] if raw_files is not None else None
    norm_files = normalize_related_files(root, rel_list)
    row_id = store_qa(root, question, answer, namespace=namespace, related_files=rel_list)
    return json.dumps({"stored_id": row_id, "namespace": namespace, "related_files": norm_files})


def _read_app_html() -> str:
    override = os.environ.get("AI_WRAP_APP_HTML", "").strip()
    if override:
        return Path(override).read_text(encoding="utf-8")
    return (importlib.resources.files("aiorch.mcp") / "assets" / "status_app.html").read_text(encoding="utf-8")


def _status_tool_result(root: Path, note: str = "") -> ToolResult:
    report = status_report(root)
    handoff = report.get("handoff") or {}
    offload = report.get("offload") or {}
    repo_off = offload.get("repo") or {}
    glob_off = offload.get("global") or {}
    kept = int(repo_off.get("tokens_kept_out_of_cloud") or 0)
    if glob_off.get("cloud_tracked"):
        cloud_tok = int(glob_off.get("cloud_24h_tokens") or 0)
        cloud_cost = float(glob_off.get("cloud_24h_cost_usd") or 0.0)
        cloud_status = f"{cloud_tok:,}t (${cloud_cost:.4f})"
    else:
        cloud_status = "not_tracked"
    parts = [
        f"ai-wrap v{report.get('version', '?')}",
        f"preset={report.get('preset', '?')}",
        f"kept_local={kept:,}t",
        f"cloud={cloud_status}",
    ]
    if handoff:
        parts.append(f"stale_commits={handoff.get('stale_commits', 0)}")
        if handoff.get("objective"):
            parts.append(f"objective={handoff['objective']}")
    summary = " | ".join(parts)
    if note:
        summary = f"{note}\n{summary}"
    return ToolResult(text=summary, structured_content=report)


_MODEL_SET_KEYS = {"path", "profile", "router", "coder", "embed_model"}


def _app_probe_models(root: Path) -> ToolResult:
    inventory = probe_local_models(root)
    backend = inventory.get("backend") or "ollama"
    endpoint = inventory.get("base_url") or inventory.get("ollama_base_url") or "(disabled)"
    status = "disabled" if backend == "none" else ("reachable" if inventory["reachable"] else "offline")
    summary = f"Backend={backend} | Profile={inventory['active_profile']} | Endpoint={endpoint} ({status})"
    return ToolResult(text=summary, structured_content={"models_inventory": inventory})


def _app_set_models(root: Path, args: dict) -> ToolResult:
    unknown = sorted(set(args) - _MODEL_SET_KEYS)
    if unknown:
        raise ValueError(f"Unsupported argument(s) for app_set_models: {', '.join(unknown)}")
    parsed: dict[str, str | None] = {}
    for key in ("profile", "router", "coder", "embed_model"):
        val = args.get(key)
        if val is not None and not isinstance(val, str):
            raise ValueError(f"Argument '{key}' must be a string.")
        parsed[key] = val
    switch_res = switch_profile_models(
        root,
        profile_name=parsed["profile"],
        router=parsed["router"],
        coder=parsed["coder"],
        embed_model=parsed["embed_model"],
        verify_installed=True,
        set_default=False,
    )
    note_parts = [f"Updated profile {switch_res['profile']} models."]
    if switch_res.get("cache_notice"):
        note_parts.append(str(switch_res["cache_notice"]))
    res = _status_tool_result(root, note=" ".join(note_parts))
    if res.structured_content is not None:
        res.structured_content["model_switch"] = switch_res
    return res


def _open_dashboard(root: Path) -> ToolResult:
    return _status_tool_result(root)


def _app_set_preset(root: Path, args: dict) -> ToolResult:
    preset = str(args.get("preset", "")).strip()
    set_global_preset(preset)
    return _status_tool_result(root, note=f"Preset set to {preset}.")


def _app_clear_cooldown(root: Path, args: dict) -> ToolResult:
    provider = str(args.get("provider", "")).strip()
    if not provider:
        raise ValueError("'provider' is required")
    cleared = clear_cooldown(root, provider)
    note = f"Cleared cooldown for {provider}." if cleared else f"No active cooldown for {provider}."
    return _status_tool_result(root, note=note)


def _app_set_cooldown(root: Path, args: dict) -> ToolResult:
    provider = str(args.get("provider", "")).strip()
    if not provider:
        raise ValueError("'provider' is required")
    minutes = int(args.get("duration_minutes", 300) or 300)
    if minutes <= 0:
        raise ValueError("'duration_minutes' must be positive")
    reason = str(args.get("reason", "rate_limit") or "rate_limit").strip()
    set_cooldown(root, provider, minutes * 60, reason)
    return _status_tool_result(root, note=f"Marked {provider} in cooldown for {minutes}m.")


def _app_prepare_resume(root: Path, args: dict) -> ToolResult:
    cd_provider = str(args.get("cooldown_provider", "") or "").strip()
    if cd_provider:
        minutes = int(args.get("duration_minutes", 300) or 300)
        if minutes <= 0:
            raise ValueError("'duration_minutes' must be positive")
        set_cooldown(root, cd_provider, minutes * 60, "rate_limit_switch")

    refreshed_shims: list[str] = []
    if context_dir(root).is_dir():
        update_state(root, None, trigger="resume")
        with shim_lock(root):
            refreshed_shims = ensure_default_shims(root)

    brief = build_handoff_prompt(root, include_warm=True)
    report = status_report(root)
    report["resume_brief"] = brief
    report["refreshed_shims"] = refreshed_shims
    note = "Prepared cross-IDE resume brief"
    if refreshed_shims:
        note += f" (synced {', '.join(refreshed_shims)})"
    if cd_provider:
        note += f"; cooled down {cd_provider}"
    return ToolResult(text=f"{note}.\n\n{brief}", structured_content=report)


def _get_repo_map(root: Path, args: dict) -> str:
    budget = int(args.get("budget_tokens", DEFAULT_BUDGET_TOKENS) or DEFAULT_BUDGET_TOKENS)
    prefix = str(args.get("prefix", "")).strip() or None
    return build_repo_map(root, budget_tokens=budget, prefix=prefix).text


def _sync_ide(root: Path, args: dict) -> str:
    targets = args.get("targets")
    if targets is not None and not isinstance(targets, list):
        raise ValueError("'targets' must be a list of strings")
    target_list = [str(t) for t in targets] if targets is not None else None
    if bool(args.get("clean", False)):
        return json.dumps(clean_ide_shims(root, targets=target_list), indent=2)
    git_exclude = bool(args.get("git_exclude", True))
    return json.dumps(sync_ide_shims(root, targets=target_list, git_exclude=git_exclude), indent=2)


def _doctor_report(root: Path, args: dict) -> str:
    check_ollama = not bool(args.get("no_ollama", False))
    report = probe_machine(root, check_ollama=check_ollama)
    checks, healthy = build_doctor_checks(root, report)
    return json.dumps({"machine": report.to_dict(), "checks": checks, "healthy": healthy}, indent=2)


def _get_usage(root: Path, args: dict) -> str:
    group_by = str(args.get("group_by", "provider") or "provider")
    since = str(args.get("since", "24h") or "24h")
    return json.dumps(usage_report(root, group_by=group_by, since=since), indent=2, default=str)


def _get_context_budget(root: Path, args: dict) -> str:
    window = int(args.get("window_tokens", DEFAULT_CONTEXT_WINDOW) or DEFAULT_CONTEXT_WINDOW)
    return json.dumps(analyze_context_budget(root, window_tokens=window), indent=2, default=str)


def _get_history(root: Path, args: dict) -> str:
    kind = str(args.get("kind", "all") or "all")
    provider = str(args.get("provider", "") or "").strip() or None
    since = str(args.get("since", "7d") or "7d")
    limit = int(args.get("limit", 25) or 25)
    rows = query_history(root, kind=kind, provider=provider, since=since, limit=limit)
    return json.dumps(rows, indent=2, default=str)


_EMPTY_SCHEMA: dict = {"type": "object", "properties": {}}
_PATH_PROP: dict = {
    "type": "string",
    "description": "Optional repository root override (defaults to server workspace).",
}


def _tool_root(default_root: Path, args: dict) -> Path:
    raw = str(args.get("path", "") or "").strip()
    return Path(raw).expanduser().resolve() if raw else default_root


def _with_path_schema(schema: dict) -> dict:
    updated = dict(schema)
    props = dict(schema.get("properties") or {})
    props["path"] = dict(_PATH_PROP)
    updated["properties"] = props
    return updated


def build_server(root: Path) -> McpServer:
    """Assemble the ai-wrap MCP tool, resource, and prompt registry for one repository."""
    tools = {
        "get_handoff": ToolDef(
            "get_handoff",
            "Read HANDOFF.md + SESSION_STATE.json with staleness status for this repo.",
            _with_path_schema(_EMPTY_SCHEMA),
            lambda args: _handoff_report(_tool_root(root, args)),
            annotations=_READONLY_ANNOTATIONS,
        ),
        "get_architecture": ToolDef(
            "get_architecture",
            "Read ARCHITECTURE.md (stack, conventions, non-negotiable constraints).",
            _with_path_schema(_EMPTY_SCHEMA),
            lambda args: _text_file(_tool_root(root, args), ARCH_FILE),
            annotations=_READONLY_ANNOTATIONS,
        ),
        "get_decisions": ToolDef(
            "get_decisions",
            "Read DECISIONS.md (append-only architectural decision log).",
            _with_path_schema(_EMPTY_SCHEMA),
            lambda args: _text_file(_tool_root(root, args), DECISIONS_FILE),
            annotations=_READONLY_ANNOTATIONS,
        ),
        "update_handoff": ToolDef(
            "update_handoff",
            "Update objective/next_action/issues/guardrails/working_set and refresh git metadata.",
            _with_path_schema(
                {
                    "type": "object",
                    "properties": {
                        "objective": {"type": "string"},
                        "next_action": {"type": "string"},
                        "known_issues": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Replaces the full known_issues list.",
                        },
                        "append_known_issues": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Appends deduplicated items to known_issues.",
                        },
                        "guardrails": {"type": "array", "items": {"type": "string"}},
                        "active_working_set": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {"path": {"type": "string"}, "purpose": {"type": "string"}},
                                "required": ["path"],
                            },
                        },
                        "no_commits": {"type": "boolean", "default": False},
                    },
                }
            ),
            lambda args: _update_handoff(_tool_root(root, args), args),
            annotations=_WRITE_ANNOTATIONS,
        ),
        "record_decision": ToolDef(
            "record_decision",
            "Append a timestamped D-NNNN entry to DECISIONS.md.",
            _with_path_schema(
                {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string"},
                        "decision": {"type": "string"},
                        "rationale": {"type": "string"},
                        "consequences": {"type": "string"},
                        "status": {"type": "string", "default": "accepted"},
                    },
                    "required": ["title", "decision"],
                }
            ),
            lambda args: _record_decision(_tool_root(root, args), args),
            annotations=_WRITE_ANNOTATIONS,
        ),
        "compress_diff": ToolDef(
            "compress_diff",
            "Compress a git diff into a deterministic skeleton (files, hunks) plus an optional fidelity-verified local"
            " Ollama overlay. Does not modify HANDOFF.md; may write a scrubbed capture under .ai-context/local/.",
            _with_path_schema(
                {
                    "type": "object",
                    "properties": {
                        "staged": {"type": "boolean", "default": False},
                        "ref": {"type": "string", "description": "Optional git ref range, e.g. HEAD~1..HEAD"},
                        "deterministic": {
                            "type": "boolean",
                            "default": False,
                            "description": "Skip the local LLM overlay (skeleton only).",
                        },
                    },
                }
            ),
            lambda args: _compress_diff(_tool_root(root, args), args),
            annotations=_READONLY_ANNOTATIONS,
        ),
        "compress_log": ToolDef(
            "compress_log",
            "Compress a build/test log into a deterministic failure skeleton plus an optional fidelity-verified local"
            " Ollama root-cause overlay. May write a scrubbed capture under .ai-context/local/.",
            _with_path_schema(
                {
                    "type": "object",
                    "properties": {
                        "log_text": {"type": "string", "description": "Raw build or test log text to compress."},
                        "deterministic": {
                            "type": "boolean",
                            "default": False,
                            "description": "Skip the local LLM overlay (skeleton only).",
                        },
                    },
                    "required": ["log_text"],
                }
            ),
            lambda args: _compress_log(_tool_root(root, args), args),
            annotations=_READONLY_ANNOTATIONS,
        ),
        "get_status": ToolDef(
            "get_status",
            "Routing preset, provider cooldowns/quota, recent routes, and local token savings.",
            _with_path_schema(_EMPTY_SCHEMA),
            lambda args: json.dumps(status_report(_tool_root(root, args)), indent=2, default=str),
            annotations=_READONLY_ANNOTATIONS,
        ),
        "run_tier0": ToolDef(
            "run_tier0",
            "Run an allowlisted deterministic Tier 0 check (or omit check to list available checks).",
            _with_path_schema(
                {
                    "type": "object",
                    "properties": {
                        "check": {"type": "string", "description": "Check name (e.g. lint, tests), or 'list'."},
                        "compress_on_fail": {"type": "boolean", "default": False},
                    },
                }
            ),
            lambda args: _run_tier0(_tool_root(root, args), args),
            annotations=_READONLY_ANNOTATIONS,
        ),
        "cache_lookup": ToolDef(
            "cache_lookup",
            "Look up a semantically similar repo Q&A answer in the local Ollama embedding cache.",
            _with_path_schema(
                {
                    "type": "object",
                    "properties": {
                        "question": {"type": "string"},
                        "threshold": {"type": "number", "default": DEFAULT_CACHE_THRESHOLD},
                        "namespace": {"type": "string", "default": "repo-qa"},
                        "include_stale": {
                            "type": "boolean",
                            "default": True,
                            "description": (
                                "Return soft-stale matches with verification hints when no fresh match exists."
                            ),
                        },
                    },
                    "required": ["question"],
                }
            ),
            lambda args: _cache_lookup(_tool_root(root, args), args),
            annotations=_READONLY_ANNOTATIONS,
        ),
        "cache_store": ToolDef(
            "cache_store",
            "Store a verified repo Q&A pair in the local Ollama embedding cache (optionally scoped to related_files).",
            _with_path_schema(
                {
                    "type": "object",
                    "properties": {
                        "question": {"type": "string"},
                        "answer": {"type": "string"},
                        "namespace": {"type": "string", "default": "repo-qa"},
                        "related_files": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": (
                                "Optional repo-relative file paths this answer depends on (survives unrelated commits)."
                            ),
                        },
                    },
                    "required": ["question", "answer"],
                }
            ),
            lambda args: _cache_store(_tool_root(root, args), args),
            annotations=_WRITE_ANNOTATIONS,
        ),
        "open_dashboard": ToolDef(
            "open_dashboard",
            "Open the interactive ai-wrap status, preset, quota, and ROI dashboard.",
            _with_path_schema(_EMPTY_SCHEMA),
            lambda args: _open_dashboard(_tool_root(root, args)),
            annotations=_READONLY_ANNOTATIONS,
            meta=_DASHBOARD_TOOL_META,
        ),
        "app_refresh_status": ToolDef(
            "app_refresh_status",
            "App-only: refresh ai-wrap status JSON for the interactive MCP App view.",
            _with_path_schema(_EMPTY_SCHEMA),
            lambda args: _open_dashboard(_tool_root(root, args)),
            annotations=_READONLY_ANNOTATIONS,
            meta=_APP_ONLY_META,
        ),
        "app_set_preset": ToolDef(
            "app_set_preset",
            "App-only: persist routing preset in ~/.ai-wrap/config.toml and return updated status.",
            _with_path_schema(
                {
                    "type": "object",
                    "properties": {"preset": {"type": "string", "enum": list(VALID_PRESETS)}},
                    "required": ["preset"],
                }
            ),
            lambda args: _app_set_preset(_tool_root(root, args), args),
            annotations=_WRITE_ANNOTATIONS,
            meta=_APP_ONLY_META,
        ),
        "app_clear_cooldown": ToolDef(
            "app_clear_cooldown",
            "App-only: clear an active provider cooldown and return updated status.",
            _with_path_schema(
                {
                    "type": "object",
                    "properties": {"provider": {"type": "string"}},
                    "required": ["provider"],
                }
            ),
            lambda args: _app_clear_cooldown(_tool_root(root, args), args),
            annotations=_WRITE_ANNOTATIONS,
            meta=_APP_ONLY_META,
        ),
        "app_set_cooldown": ToolDef(
            "app_set_cooldown",
            "App-only: mark a provider or IDE subscription in cooldown and return updated status.",
            _with_path_schema(
                {
                    "type": "object",
                    "properties": {
                        "provider": {"type": "string"},
                        "duration_minutes": {"type": "integer", "default": 300},
                        "reason": {"type": "string", "default": "rate_limit"},
                    },
                    "required": ["provider"],
                }
            ),
            lambda args: _app_set_cooldown(_tool_root(root, args), args),
            annotations=_WRITE_ANNOTATIONS,
            meta=_APP_ONLY_META,
        ),
        "app_prepare_resume": ToolDef(
            "app_prepare_resume",
            "App-only: refresh handoff & existing IDE shims, optionally mark cooldown, and return resume brief.",
            _with_path_schema(
                {
                    "type": "object",
                    "properties": {
                        "cooldown_provider": {"type": "string"},
                        "duration_minutes": {"type": "integer", "default": 300},
                    },
                }
            ),
            lambda args: _app_prepare_resume(_tool_root(root, args), args),
            annotations=_WRITE_ANNOTATIONS,
            meta=_APP_ONLY_META,
        ),
        "app_probe_models": ToolDef(
            "app_probe_models",
            "App-only: probe installed/loaded Ollama models and curated 3-role suggestions.",
            _with_path_schema(_EMPTY_SCHEMA),
            lambda args: _app_probe_models(_tool_root(root, args)),
            annotations=_READONLY_ANNOTATIONS,
            meta=_APP_ONLY_META,
        ),
        "app_set_models": ToolDef(
            "app_set_models",
            "App-only: switch installed router/coder/embed_model in ~/.ai-wrap/config.toml (heavy CLI-only).",
            _with_path_schema(
                {
                    "type": "object",
                    "properties": {
                        "profile": {"type": "string"},
                        "router": {"type": "string"},
                        "coder": {"type": "string"},
                        "embed_model": {"type": "string"},
                    },
                }
            ),
            lambda args: _app_set_models(_tool_root(root, args), args),
            annotations=_WRITE_ANNOTATIONS,
            meta=_APP_ONLY_META,
        ),
        "get_repo_map": ToolDef(
            "get_repo_map",
            "Return a token-budgeted structural symbol map of supported source files (working-set prioritized).",
            _with_path_schema(
                {
                    "type": "object",
                    "properties": {
                        "budget_tokens": {"type": "integer", "default": DEFAULT_BUDGET_TOKENS},
                        "prefix": {
                            "type": "string",
                            "description": "Optional path prefix filter (e.g. src/aiorch/mcp).",
                        },
                    },
                }
            ),
            lambda args: _get_repo_map(_tool_root(root, args), args),
            annotations=_READONLY_ANNOTATIONS,
        ),
        "sync_ide": ToolDef(
            "sync_ide",
            (
                "Write or clean gitignored IDE rule shims "
                "(.claude/CLAUDE.local.md, .cursor/rules/ai-wrap.mdc, .clinerules/ai-wrap.md; "
                "opt-in targets: copilot -> .github/copilot-instructions.md, agents -> AGENTS.md)."
            ),
            _with_path_schema(
                {
                    "type": "object",
                    "properties": {
                        "targets": {
                            "type": "array",
                            "items": {"type": "string", "enum": list(SHIM_TARGETS)},
                            "description": "Defaults to ['claude', 'cursor', 'cline'].",
                        },
                        "clean": {"type": "boolean", "default": False},
                        "git_exclude": {"type": "boolean", "default": True},
                    },
                }
            ),
            lambda args: _sync_ide(_tool_root(root, args), args),
            annotations=_WRITE_ANNOTATIONS,
        ),
        "doctor": ToolDef(
            "doctor",
            "Read-only: inspect hardware/VRAM, recommended profile, Ollama models, IDEs, and repo health.",
            _with_path_schema(
                {
                    "type": "object",
                    "properties": {
                        "no_ollama": {"type": "boolean", "default": False, "description": "Skip Ollama HTTP check."}
                    },
                }
            ),
            lambda args: _doctor_report(_tool_root(root, args), args),
            annotations=_READONLY_ANNOTATIONS,
        ),
        "get_usage": ToolDef(
            "get_usage",
            "Read-only: multi-window quota/spend usage grouped by provider, project, subscription, model, or client.",
            _with_path_schema(
                {
                    "type": "object",
                    "properties": {
                        "group_by": {
                            "type": "string",
                            "enum": ["provider", "project", "subscription", "model", "client"],
                            "default": "provider",
                        },
                        "since": {"type": "string", "default": "24h"},
                    },
                }
            ),
            lambda args: _get_usage(_tool_root(root, args), args),
            annotations=_READONLY_ANNOTATIONS,
        ),
        "get_context_budget": ToolDef(
            "get_context_budget",
            "Read-only: measure .ai-context/, working set, repo map, and IDE shim tokens against a context window.",
            _with_path_schema(
                {
                    "type": "object",
                    "properties": {
                        "window_tokens": {"type": "integer", "default": DEFAULT_CONTEXT_WINDOW},
                    },
                }
            ),
            lambda args: _get_context_budget(_tool_root(root, args), args),
            annotations=_READONLY_ANNOTATIONS,
        ),
        "get_history": ToolDef(
            "get_history",
            "Read-only: query recent proxy requests, local compressions, and handoff checkpoints.",
            _with_path_schema(
                {
                    "type": "object",
                    "properties": {
                        "kind": {
                            "type": "string",
                            "enum": ["all", "handoff", "request", "compression"],
                            "default": "all",
                        },
                        "provider": {"type": "string"},
                        "since": {"type": "string", "default": "7d"},
                        "limit": {"type": "integer", "default": 25},
                    },
                }
            ),
            lambda args: _get_history(_tool_root(root, args), args),
            annotations=_READONLY_ANNOTATIONS,
        ),
    }
    resources = {
        "ai-context://handoff": ResourceDef(
            "ai-context://handoff", "HANDOFF.md", "text/markdown", lambda: _text_file(root, "HANDOFF.md")
        ),
        "ai-context://architecture": ResourceDef(
            "ai-context://architecture", "ARCHITECTURE.md", "text/markdown", lambda: _text_file(root, ARCH_FILE)
        ),
        "ai-context://decisions": ResourceDef(
            "ai-context://decisions", "DECISIONS.md", "text/markdown", lambda: _text_file(root, DECISIONS_FILE)
        ),
        "ai-context://session-state": ResourceDef(
            "ai-context://session-state",
            "SESSION_STATE.json",
            "application/json",
            lambda: json.dumps(load_state(root).model_dump(mode="json"), indent=2, default=str),
        ),
        APP_RESOURCE_URI: ResourceDef(
            APP_RESOURCE_URI,
            "ai-wrap",
            APP_MIME_TYPE,
            _read_app_html,
            meta={"ui": {"prefersBorder": False}},
        ),
    }
    prompts = {
        "handoff_brief": PromptDef(
            "handoff_brief",
            "Current compact <ai-wrap-handoff> brief with live git delta for cross-IDE continuity.",
            [],
            lambda args: build_handoff_prompt(root, include_warm=True),
        )
    }
    return McpServer(tools=tools, resources=resources, prompts=prompts)
