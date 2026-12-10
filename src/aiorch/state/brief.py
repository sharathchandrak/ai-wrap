"""D5-safe handoff brief builder shared across MCP prompts and Phase 3 proxy injection."""

from __future__ import annotations

import json
import re
from pathlib import Path

from aiorch.compress.filtering import scrub_secrets
from aiorch.state import gitinfo
from aiorch.state.store import StateError, handoff_path, load_state
from aiorch.telemetry.db import db_path, get_runtime_state

MARKER = "<ai-wrap-handoff"
BRIEF_CHAR_CAP = 3200  # ~800 tokens
_CLOSE_TAG_RE = re.compile(r"</ai-wrap-handoff\s*>", re.IGNORECASE)


def _sanitize_brief(text: str) -> str:
    cleaned = scrub_secrets(text)
    cleaned = _CLOSE_TAG_RE.sub("&lt;/ai-wrap-handoff&gt;", cleaned)
    return cleaned.replace("<!-- ai-wrap:managed -->", "[ai-wrap:managed]")


def load_last_verification(root: Path) -> dict | None:
    """Return machine-local Tier 0 last verification metadata, or None."""
    if not db_path(root).exists():
        return None
    try:
        raw = get_runtime_state(root, "last_verification")
        if not raw:
            return None
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def load_brief(root: Path) -> str:
    """Return compact handoff text for proxy injection, or '' if uninitialized."""
    try:
        state = load_state(root)
        text = state.ai_brief.strip()
        if not text:
            hp = handoff_path(root)
            text = hp.read_text(encoding="utf-8").strip() if hp.exists() else ""
    except StateError:
        return ""
    if len(text) > BRIEF_CHAR_CAP:
        text = text[:BRIEF_CHAR_CAP] + "\n... (handoff truncated by ai-wrap)"
    return _sanitize_brief(text)


def _state_sections(state) -> list[str]:
    parts: list[str] = [f"Project: {state.project.name} ({state.project.stack.value})"]
    if state.branch or state.head_sha:
        parts.append(f"Branch: {state.branch or 'n/a'} · HEAD: {(state.head_sha or 'n/a')[:7]}")
    if state.current_objective:
        parts.append(f"Objective: {state.current_objective}")
    if state.next_action:
        parts.append(f"Immediate next action: {state.next_action}")
    if state.guardrails:
        parts.append("Guardrails:\n" + "\n".join(f"- {g}" for g in state.guardrails))
    if state.active_working_set:
        ws_lines = [f"- {w.path}" + (f" — {w.purpose}" if w.purpose else "") for w in state.active_working_set]
        parts.append("Active working set:\n" + "\n".join(ws_lines))
    if state.known_issues:
        parts.append("Known issues:\n" + "\n".join(f"- {i}" for i in state.known_issues))
    return parts


def _git_context_sections(root: Path, state) -> list[str]:
    """Compact recent-commit and live-delta lines (never re-dumps the raw HANDOFF.md)."""
    parts: list[str] = []
    if state.recent_commits:
        lines = [f"- {c.sha} {c.subject}" for c in state.recent_commits[:3]]
        parts.append("Recent commits:\n" + "\n".join(lines))
    if not gitinfo.is_git_repo(root):
        return parts
    commits = gitinfo.commits_since(root, state.head_sha)
    if commits:
        parts.append(f"Live git delta: {len(commits)} commit(s) since handoff.")
    dirty = gitinfo.changed_files(root)
    if dirty:
        lines = [f"- {c.status.strip() or '??'} {c.path}" for c in dirty[:10]]
        if len(dirty) > 10:
            lines.append(f"- (+{len(dirty) - 10} more)")
        parts.append("Working tree changes:\n" + "\n".join(lines))
    return parts


def build_handoff_prompt(root: Path) -> str:
    """Render an up-to-date, repo-context-tagged brief for MCP `prompts/get`."""
    try:
        state = load_state(root)
    except StateError:
        return "No .ai-context/ found in this repository. Run `ai-wrap init` first."

    parts = _state_sections(state)
    ver = load_last_verification(root)
    if ver:
        outcome = "PASS" if ver.get("ok") else "FAIL"
        ts = str(ver.get("ts", ""))[:19]
        parts.append(
            f"Last Tier 0 check: {ver.get('check', '?')} {outcome} "
            f"(exit {ver.get('returncode', '?')}, {ver.get('duration_ms', 0)}ms, {ts}Z)"
        )
    parts.extend(_git_context_sections(root, state))

    if ai_brief := state.ai_brief.strip():
        parts.append(f"Diff brief:\n{ai_brief}")

    body = _sanitize_brief("\n\n".join(parts))
    if len(body) > BRIEF_CHAR_CAP:
        body = body[:BRIEF_CHAR_CAP] + "\n... (handoff truncated by ai-wrap)"
    return f'{MARKER} source="HANDOFF.md" trust="repo-context">\n{body}\n</ai-wrap-handoff>'
