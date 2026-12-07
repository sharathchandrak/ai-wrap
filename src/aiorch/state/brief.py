"""D5-safe handoff brief builder shared across MCP prompts and Phase 3 proxy injection."""

from __future__ import annotations

from pathlib import Path

from aiorch.state import gitinfo
from aiorch.state.store import StateError, handoff_path, load_state

MARKER = "<ai-wrap-handoff"
BRIEF_CHAR_CAP = 3200  # ~800 tokens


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
    return text


def _state_sections(state) -> list[str]:
    parts: list[str] = [f"Project: {state.project.name} ({state.project.stack.value})"]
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


def build_handoff_prompt(root: Path) -> str:
    """Render an up-to-date, repo-context-tagged brief for MCP `prompts/get`."""
    try:
        state = load_state(root)
    except StateError:
        return "No .ai-context/ found in this repository. Run `ai-wrap init` first."

    parts = _state_sections(state)
    if gitinfo.is_git_repo(root):
        commits = gitinfo.commits_since(root, state.head_sha)
        dirty = gitinfo.changed_files(root)
        if commits or dirty:
            parts.append(f"Live git delta: {len(commits)} commit(s) since handoff, {len(dirty)} uncommitted change(s).")

    if brief := load_brief(root):
        parts.append(f"Diff/Handoff brief:\n{brief}")

    body = "\n\n".join(parts)
    if len(body) > BRIEF_CHAR_CAP:
        body = body[:BRIEF_CHAR_CAP] + "\n... (handoff truncated by ai-wrap)"
    return f'{MARKER} source="HANDOFF.md" trust="repo-context">\n{body}\n</ai-wrap-handoff>'
