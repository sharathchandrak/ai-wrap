"""Handoff injection on provider switch (guardrail 3).

Trigger: the selected provider differs from the last provider recorded for this
repo (``telemetry.db`` runtime_state; in-memory fallback when no ``.ai-context/``
exists). Never mutates git-tracked ``SESSION_STATE.json`` or ``HANDOFF.md``.
Injection is content-deduplicated via ``<ai-wrap-handoff``.
"""

from __future__ import annotations

from pathlib import Path

from aiorch.state.brief import MARKER, load_brief
from aiorch.state.store import StateError, load_state
from aiorch.telemetry.db import get_runtime_state, set_runtime_state

_memory: dict[str, str] = {}  # repo -> last provider (no-.ai-context fallback)


def current_provider(root: Path) -> str | None:
    recorded = get_runtime_state(root, "active_provider")
    if recorded:
        return recorded
    if str(root) in _memory:
        return _memory[str(root)]
    try:
        return load_state(root).active_provider
    except StateError:
        return None


def note_provider(root: Path, provider: str) -> None:
    _memory[str(root)] = provider
    if (root / ".ai-context").is_dir():
        set_runtime_state(root, "active_provider", provider)


def _has_marker(messages: list[dict]) -> bool:
    for msg in messages:
        if msg.get("role") not in ("system", "developer"):
            continue
        content = msg.get("content")
        if isinstance(content, str) and MARKER in content:
            return True
        if isinstance(content, list) and any(
            isinstance(part, dict) and MARKER in str(part.get("text", "")) for part in content
        ):
            return True
    return False


def maybe_inject(root: Path, payload: dict, provider: str, *, enabled: bool) -> dict:
    """Prepend the compressed handoff to the system prompt when switching providers."""
    if not enabled or current_provider(root) == provider:
        return payload
    messages = payload.get("messages", [])
    if _has_marker(messages):
        return payload  # already injected upstream in this conversation
    brief = load_brief(root)
    if not brief:
        return payload
    block = f'{MARKER} source="HANDOFF.md" trust="repo-context">\n{brief}\n</ai-wrap-handoff>'
    injected = dict(payload)
    msgs = list(messages)
    if msgs and msgs[0].get("role") == "system":
        first_content = msgs[0].get("content")
        if isinstance(first_content, str):
            msgs[0] = {**msgs[0], "content": first_content + "\n\n" + block}
        elif isinstance(first_content, list):
            msgs[0] = {**msgs[0], "content": [*first_content, {"type": "text", "text": "\n\n" + block}]}
        else:
            msgs.insert(0, {"role": "system", "content": block})
    else:
        msgs.insert(0, {"role": "system", "content": block})
    injected["messages"] = msgs
    return injected
