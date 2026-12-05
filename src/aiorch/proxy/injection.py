"""Handoff injection on provider switch (guardrail 3).

Trigger: the selected provider differs from the last provider recorded for this
repo (``SESSION_STATE.json.active_provider``; in-memory fallback when no
``.ai-context/`` exists). Injection is content-deduplicated: if any system
message already carries the ``<ai-wrap-handoff`` marker, nothing is added —
so consecutive turns through the same conversation never accumulate copies.
"""

from __future__ import annotations

from pathlib import Path

from aiorch.state.store import StateError, handoff_path, load_state, save_state

MARKER = "<ai-wrap-handoff"
_BRIEF_CHAR_CAP = 3200  # ~800 tokens
_memory: dict[str, str] = {}  # repo -> last provider (no-.ai-context fallback)


def current_provider(root: Path) -> str | None:
    try:
        return load_state(root).active_provider
    except StateError:
        return _memory.get(str(root))


def note_provider(root: Path, provider: str) -> None:
    _memory[str(root)] = provider
    try:
        state = load_state(root)
    except StateError:
        return
    if state.active_provider != provider:
        state.active_provider = provider
        save_state(root, state)


def load_brief(root: Path) -> str:
    try:
        state = load_state(root)
        text = state.ai_brief.strip()
        if not text:
            hp = handoff_path(root)
            text = hp.read_text(encoding="utf-8").strip() if hp.exists() else ""
    except StateError:
        return ""
    if len(text) > _BRIEF_CHAR_CAP:
        text = text[:_BRIEF_CHAR_CAP] + "\n... (handoff truncated by ai-wrap)"
    return text


def maybe_inject(root: Path, payload: dict, provider: str, *, enabled: bool) -> dict:
    """Prepend the compressed handoff to the system prompt when switching providers."""
    if not enabled or current_provider(root) == provider:
        return payload
    messages = payload.get("messages", [])
    for msg in messages:
        if msg.get("role") == "system" and MARKER in str(msg.get("content")):
            return payload  # already injected upstream in this conversation
    brief = load_brief(root)
    if not brief:
        return payload
    block = f'{MARKER} source="HANDOFF.md">\n{brief}\n</ai-wrap-handoff>'
    injected = dict(payload)
    msgs = list(messages)
    if msgs and msgs[0].get("role") == "system" and isinstance(msgs[0].get("content"), str):
        msgs[0] = {**msgs[0], "content": msgs[0]["content"] + "\n\n" + block}
    else:
        msgs.insert(0, {"role": "system", "content": block})
    injected["messages"] = msgs
    return injected
