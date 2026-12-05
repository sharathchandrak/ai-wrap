"""MCP tools and resources over .ai-context/ and telemetry (local-only, no cloud)."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path

from aiorch.compress.diff_compressor import run_diff_compression
from aiorch.compress.schemas import render_diff_brief
from aiorch.mcp.server import McpServer, ResourceDef, ToolDef
from aiorch.state import gitinfo
from aiorch.state.store import (
    ARCH_FILE,
    DECISIONS_FILE,
    context_dir,
    handoff_path,
    load_state,
    refresh_git_facts,
    save_state,
)
from aiorch.status import status_report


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


def _update_handoff(root: Path, args: dict) -> str:
    """Agent-invoked update: only the provided fields change, then git facts refresh."""
    state = load_state(root)
    changed: list[str] = []
    if "objective" in args:
        state.current_objective = str(args["objective"])
        changed.append("current_objective")
    if "next_action" in args:
        state.next_action = str(args["next_action"])
        changed.append("next_action")
    if "known_issues" in args:
        issues = args["known_issues"]
        if not isinstance(issues, list):
            raise ValueError("known_issues must be a list of strings")
        state.known_issues = [str(i) for i in issues]
        changed.append("known_issues")
    if not changed:
        raise ValueError("Provide at least one of: objective, next_action, known_issues")
    state, appended = refresh_git_facts(state, root)
    save_state(root, state)
    return json.dumps({"updated": changed, "commits_appended": appended, "handoff": str(handoff_path(root))})


def _record_decision(root: Path, args: dict) -> str:
    title = str(args.get("title", "")).strip()
    decision = str(args.get("decision", "")).strip()
    if not title or not decision:
        raise ValueError("Both 'title' and 'decision' are required")
    rationale = str(args.get("rationale", "")).strip() or "(not recorded)"
    status = str(args.get("status", "accepted"))
    path = context_dir(root) / DECISIONS_FILE
    text = path.read_text(encoding="utf-8") if path.exists() else f"# Decisions — {root.name}\n"
    existing = [int(m.group(1)) for m in re.finditer(r"## D-(\d{4})", text)]
    next_id = max(existing, default=0) + 1
    entry = (
        f"\n\n## D-{next_id:04d} — {title}\n\n"
        f"- Date: {datetime.now(UTC):%Y-%m-%d}\n"
        f"- Status: {status}\n"
        f"- Decision: {decision}\n"
        f"- Rationale: {rationale}\n"
    )
    with path.open("a", encoding="utf-8") as fh:
        fh.write(entry)
    return json.dumps({"recorded": f"D-{next_id:04d}", "file": str(path)})

def _compress_diff(root: Path, args: dict) -> str:
    outcome = run_diff_compression(
        root, staged=bool(args.get("staged")), ref=args.get("ref") or None
    )
    return render_diff_brief(outcome.summary, notes=outcome.notes)  # type: ignore[arg-type]


_EMPTY_SCHEMA: dict = {"type": "object", "properties": {}}


def build_server(root: Path) -> McpServer:
    """Assemble the ai-wrap MCP tool/resource registry for one repository."""
    tools = {
        "get_handoff": ToolDef(
            "get_handoff",
            "Read HANDOFF.md + SESSION_STATE.json with staleness status for this repo.",
            _EMPTY_SCHEMA,
            lambda args: _handoff_report(root),
        ),
        "get_architecture": ToolDef(
            "get_architecture",
            "Read ARCHITECTURE.md (stack, conventions, non-negotiable constraints).",
            _EMPTY_SCHEMA,
            lambda args: _text_file(root, ARCH_FILE),
        ),
        "get_decisions": ToolDef(
            "get_decisions",
            "Read DECISIONS.md (append-only architectural decision log).",
            _EMPTY_SCHEMA,
            lambda args: _text_file(root, DECISIONS_FILE),
        ),
        "update_handoff": ToolDef(
            "update_handoff",
            "Set current_objective / next_action / known_issues and refresh git metadata.",
            {
                "type": "object",
                "properties": {
                    "objective": {"type": "string"},
                    "next_action": {"type": "string"},
                    "known_issues": {"type": "array", "items": {"type": "string"}},
                },
            },
            lambda args: _update_handoff(root, args),
        ),
        "record_decision": ToolDef(
            "record_decision",
            "Append a timestamped D-NNNN entry to DECISIONS.md.",
            {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "decision": {"type": "string"},
                    "rationale": {"type": "string"},
                    "status": {"type": "string", "default": "accepted"},
                },
                "required": ["title", "decision"],
            },
            lambda args: _record_decision(root, args),
        ),
        "compress_diff": ToolDef(
            "compress_diff",
            "Compress a git diff with the local Ollama model into a handoff digest.",
            {
                "type": "object",
                "properties": {
                    "staged": {"type": "boolean", "default": False},
                    "ref": {"type": "string", "description": "Optional git ref range, e.g. HEAD~1..HEAD"},
                },
            },
            lambda args: _compress_diff(root, args),
        ),
        "get_status": ToolDef(
            "get_status",
            "Routing preset, provider cooldowns/quota, recent routes, and local token savings.",
            _EMPTY_SCHEMA,
            lambda args: json.dumps(status_report(root), indent=2, default=str),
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
    }
    return McpServer(tools=tools, resources=resources)

