"""D5-safe handoff brief builder shared across MCP prompts and Phase 3 proxy injection."""

from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path

from aiorch.compress.filtering import read_git_head_sha, scrub_secrets, warm_head_matches
from aiorch.state import gitinfo
from aiorch.state.store import StateError, handoff_path, load_state
from aiorch.state.warm_context import format_warm_block, warm_context_path
from aiorch.telemetry.db import db_path, get_runtime_state

MARKER = "<ai-wrap-handoff"
BRIEF_CHAR_CAP = 3200  # ~800 tokens
WARM_BLOCK_CAP = 1200
WARM_BRIEF_TOTAL_CAP = 4400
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
    live_branch = gitinfo.current_branch(root)
    if live_branch and state.branch and live_branch != state.branch:
        parts.append(f"Live branch: {live_branch} (handoff recorded {state.branch})")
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


def _format_verification_line(ver: dict) -> str:
    outcome = "PASS" if ver.get("ok") else "FAIL"
    ts = str(ver.get("ts", ""))[:19]
    line = (
        f"Last Tier 0 check: {ver.get('check', '?')} {outcome} "
        f"(exit {ver.get('returncode', '?')}, {ver.get('duration_ms', 0)}ms, {ts}Z)"
    )
    if cap := str(ver.get("capture_path") or "").strip():
        line += f" | capture: {cap}"
    if exc := " ".join(str(ver.get("excerpt") or "").split()):
        line += f" | excerpt: {exc[:240]}"
    return line


def _warm_entry_drifted(root: Path, item: object) -> bool:
    if not isinstance(item, dict):
        return True
    rel = str(item.get("path") or "").strip()
    if not rel:
        return True
    try:
        st = os.stat(root / rel)
    except (OSError, ValueError):
        return True
    return not stat.S_ISREG(st.st_mode) or st.st_mtime_ns != item.get("mtime_ns") or st.st_size != item.get("size")


def _warm_dirty_stale(root: Path, state, warm: dict) -> bool:
    expected_sha = read_git_head_sha(root) or str(state.head_sha or "")
    if not warm_head_matches(root, str(warm.get("head_sha") or ""), expected_sha):
        return True
    dirty_files = warm.get("dirty_files")
    if not isinstance(dirty_files, list):
        return True
    return any(_warm_entry_drifted(root, item) for item in dirty_files)


def _sanitize_warm_payload(warm: dict) -> dict:
    sanitized = dict(warm)
    for key in ("hot_symbols", "diff_skeleton"):
        if key in sanitized and sanitized[key] is not None:
            sanitized[key] = _sanitize_brief(str(sanitized[key]))
    topics = sanitized.get("cached_qa_topics")
    if isinstance(topics, list):
        sanitized["cached_qa_topics"] = [
            {**t, "question": _sanitize_brief(str(t.get("question") or ""))} if isinstance(t, dict) else t
            for t in topics
        ]
    return sanitized


def _load_warm_section(root: Path, state, max_chars: int) -> str:
    if max_chars <= 0:
        return ""
    try:
        warm = json.loads(warm_context_path(root).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return ""
    if not isinstance(warm, dict):
        return ""
    stale = _warm_dirty_stale(root, state, warm)
    block = format_warm_block(_sanitize_warm_payload(warm), stale=stale, max_chars=max_chars)
    if not block:
        return ""
    cleaned = _sanitize_brief(block)
    return cleaned if len(cleaned) <= max_chars else cleaned[:max_chars].rstrip()


def build_handoff_prompt(root: Path, *, include_warm: bool = False) -> str:
    """Render an up-to-date, repo-context-tagged brief for MCP `prompts/get`."""
    try:
        state = load_state(root)
    except StateError:
        return "No .ai-context/ found in this repository. Run `ai-wrap init` first."

    parts = _state_sections(state)
    if ver := load_last_verification(root):
        parts.append(_format_verification_line(ver))
    parts.extend(_git_context_sections(root, state))

    if ai_brief := state.ai_brief.strip():
        parts.append(f"Diff brief:\n{ai_brief}")

    human_body = _sanitize_brief("\n\n".join(parts))
    if len(human_body) > BRIEF_CHAR_CAP:
        human_body = human_body[:BRIEF_CHAR_CAP] + "\n... (handoff truncated by ai-wrap)"

    body = human_body
    if include_warm:
        wrapper_len = len(f'{MARKER} source="HANDOFF.md" trust="repo-context">\n\n</ai-wrap-handoff>')
        warm_budget = min(WARM_BLOCK_CAP, max(0, WARM_BRIEF_TOTAL_CAP - len(human_body) - 2 - wrapper_len))
        if warm_block := _load_warm_section(root, state, warm_budget):
            body = f"{human_body}\n\n{warm_block}"

    return f'{MARKER} source="HANDOFF.md" trust="repo-context">\n{body}\n</ai-wrap-handoff>'
