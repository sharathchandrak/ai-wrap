"""Tier classification and provider-chain construction (no LLM on the hot path).

Order of decisions: inline @tag override > model-name alias > preset/heuristics
> optional llama3.2 triage (only when ambiguous). Heuristics are deterministic
and cost zero tokens.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Mapping

from aiorch.config import ProviderConfig, RoutingConfig

TAG_RE = re.compile(r"@(local|gemini|claude|cloud)\b", re.IGNORECASE)
ROUTINE_RE = re.compile(
    r"\b(docstring|commit message|regex|boilerplate|rename|format(ting)?|summari[sz]e|typo|comment|small fix)\b",
    re.IGNORECASE,
)
COMPLEX_RE = re.compile(
    r"\b(architect|refactor|debug|design|review|security|optimi[sz]e|multi-file|migrate|explain why)\b",
    re.IGNORECASE,
)


class RoutingError(RuntimeError):
    pass


def strip_tags(payload: dict) -> tuple[dict, str | None]:
    """Remove @local/@gemini/@claude/@cloud from user text. Returns (clean, latest_alias)."""
    cleaned = copy.deepcopy(payload)
    forced: str | None = None
    for msg in cleaned.get("messages", []):
        if msg.get("role") != "user":
            continue
        content = msg.get("content")
        if isinstance(content, str):
            found = TAG_RE.findall(content)
            if found:
                forced = found[-1].lower()
            msg["content"] = TAG_RE.sub("", content).strip()
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    text = str(part.get("text", ""))
                    found = TAG_RE.findall(text)
                    if found:
                        forced = found[-1].lower()
                    part["text"] = TAG_RE.sub("", text).strip()
    return cleaned, forced


def last_user_text(payload: dict) -> str:
    for msg in reversed(payload.get("messages", [])):
        if msg.get("role") == "user":
            content = msg.get("content")
            if isinstance(content, str):
                return content
            return " ".join(str(p.get("text", "")) for p in content or [] if isinstance(p, dict))
    return ""


def classify(payload: dict, routing: RoutingConfig) -> tuple[str, str]:
    """-> (tier, reason); tier is 'local' | 'cloud' | 'triage'."""
    text = last_user_text(payload)
    has_tools = bool(payload.get("tools"))
    if routing.preset == "max_quality":
        return "cloud", "preset:max_quality"
    if routing.preset == "quota_saver":
        return "local", "preset:quota_saver"
    if COMPLEX_RE.search(text):
        return "cloud", "heuristic:complex-task"
    if ROUTINE_RE.search(text) and not has_tools:
        return "local", "heuristic:routine-task"
    if not has_tools and len(payload.get("messages", [])) <= 2 and len(text) <= 400:
        return "local", "heuristic:short-simple"
    if routing.triage:
        return "triage", "ambiguous"
    return "cloud", "ambiguous-default-cloud"


def resolve_forced(alias: str, providers: dict[str, ProviderConfig], adapters: Mapping[str, object]) -> str:
    if alias == "local":
        if "local" not in adapters:
            raise RoutingError("@local requested but local runtime backend is disabled ('none').")
        return "local"
    ordered = [
        (name, cfg) for name, cfg in sorted(providers.items(), key=lambda kv: kv[1].priority) if name in adapters
    ]
    if alias == "cloud":
        if ordered:
            return ordered[0][0]
        raise RoutingError("@cloud requested but no cloud providers are configured.")
    for name, cfg in ordered:
        if (
            name == alias
            or (alias == "claude" and cfg.adapter == "anthropic")
            or (alias == "gemini" and cfg.adapter == "gemini")
        ):
            return name
    raise RoutingError(f"Override @{alias} requested but no matching provider is configured.")


def build_chain(
    tier: str,
    providers: dict[str, ProviderConfig],
    routing: RoutingConfig,
    *,
    adapters: Mapping[str, object] | None = None,
) -> list[str]:
    cloud = [name for name, _ in sorted(providers.items(), key=lambda kv: kv[1].priority)]
    has_local = True if adapters is None else ("local" in adapters)
    if tier == "local":
        return ["local", *cloud] if has_local else cloud  # local first; cloud as backup when configured
    return [*cloud, "local"] if (routing.local_fallback and has_local) else cloud
