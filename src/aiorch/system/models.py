"""On-demand local model discovery and safe profile switching (D5-safe)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from aiorch.cache.semantic import cache_stats, prefix_scheme_for_model
from aiorch.compress.ollama_client import OllamaClient, OllamaError, canonical_ollama_tag
from aiorch.compress.service import resolve_active_profile
from aiorch.config import (
    _MODEL_NAME_RE,
    ConfigError,
    GlobalConfig,
    load_global_config,
    resolve_ollama_url,
    save_profile_selection,
)
from aiorch.system.recommender import catalog_suggestions

_EMBED_HINTS: tuple[str, ...] = ("embed", "minilm", "bge", "e5-")
_SUGGESTION_ROLES: tuple[Literal["router", "coder", "embed_model"], ...] = ("router", "coder", "embed_model")


def is_embed_model(tag: str) -> bool:
    """Return True when a model tag matches known embedding-model naming hints."""
    low = tag.lower()
    return any(hint in low for hint in _EMBED_HINTS)


def _make_probe_client(cfg: GlobalConfig) -> OllamaClient:
    return OllamaClient(
        resolve_ollama_url(cfg),
        connect_timeout=min(2.0, cfg.ollama.connect_timeout_s),
        read_timeout=2.0,
    )


def _fetch_inventory(cfg: GlobalConfig, client: OllamaClient | None) -> tuple[bool, str | None, list[str], list[str]]:
    owns_client = client is None
    active = client or _make_probe_client(cfg)
    try:
        try:
            installed = active.list_models()
        except OllamaError as exc:
            return False, str(exc), [], []
        try:
            loaded = active.loaded_models()
        except OllamaError:
            loaded = set()
        return True, None, installed, sorted(loaded)
    finally:
        if owns_client:
            active.close()


def probe_local_models(
    root: Path,
    *,
    check_ollama: bool = True,
    client: OllamaClient | None = None,
) -> dict[str, object]:
    """Inspect active profile models plus optional 2-second Ollama inventory (zero GPU subprocesses)."""
    global_cfg = load_global_config()
    profile_name, profile, profile_source = resolve_active_profile(root, global_cfg=global_cfg)
    base_url = resolve_ollama_url(global_cfg)
    if check_ollama:
        reachable, error, installed, loaded = _fetch_inventory(global_cfg, client)
    else:
        reachable, error, installed, loaded = False, None, [], []

    embed_models = [tag for tag in installed if is_embed_model(tag)]
    chat_models = [tag for tag in installed if not is_embed_model(tag)]
    installed_canon = {canonical_ollama_tag(tag) for tag in installed}

    suggestions: dict[str, list[dict[str, object]]] = {}
    for role in _SUGGESTION_ROLES:
        suggestions[role] = [
            {
                **item,
                "installed": canonical_ollama_tag(str(item["tag"])) in installed_canon,
                "pull_command": f"ollama pull {item['tag']}",
            }
            for item in catalog_suggestions(role)
        ]

    return {
        "active_profile": profile_name,
        "profile_source": profile_source,
        "ollama_base_url": base_url,
        "reachable": reachable,
        "error": error,
        "configured": {
            "router": profile.router,
            "coder": profile.coder,
            "heavy": profile.heavy,
            "embed_model": profile.embed_model,
        },
        "installed": installed,
        "chat_models": chat_models,
        "embed_models": embed_models,
        "loaded": loaded,
        "suggestions": suggestions,
    }


def _collect_role_updates(
    *,
    router: str | None,
    coder: str | None,
    heavy: str | None,
    embed_model: str | None,
) -> dict[str, str]:
    updates: dict[str, str] = {}
    for role, val in (("router", router), ("coder", coder), ("heavy", heavy), ("embed_model", embed_model)):
        if val is not None:
            clean = val.strip()
            if not _MODEL_NAME_RE.match(clean):
                raise ConfigError(f"Invalid {role} model identifier: {val!r}")
            updates[role] = clean
    if not updates:
        raise ConfigError("At least one model role must be specified.")
    return updates


def _verify_models_installed(cfg: GlobalConfig, updates: dict[str, str], client: OllamaClient | None) -> None:
    for role, val in updates.items():
        if role != "embed_model" and is_embed_model(val):
            raise ConfigError(f"Embedding model '{val}' cannot be assigned to chat role '{role}'.")
    owns_client = client is None
    active = client or _make_probe_client(cfg)
    try:
        installed = {canonical_ollama_tag(tag) for tag in active.list_models()}
    except OllamaError as exc:
        raise ConfigError(f"Cannot verify installed models against Ollama: {exc}") from exc
    finally:
        if owns_client:
            active.close()
    for val in updates.values():
        if canonical_ollama_tag(val) not in installed:
            raise ConfigError(f"Model '{val}' is not installed in Ollama. Run: ollama pull {val}")


def switch_profile_models(
    root: Path,
    *,
    router: str | None = None,
    coder: str | None = None,
    heavy: str | None = None,
    embed_model: str | None = None,
    profile_name: str | None = None,
    verify_installed: bool = True,
    set_default: bool = False,
    client: OllamaClient | None = None,
) -> dict[str, object]:
    """Validate and update model selections for one profile without clobbering global default_profile."""
    global_cfg = load_global_config()
    effective_profile, _, _ = resolve_active_profile(root, global_cfg=global_cfg)
    target_profile = profile_name.strip() if profile_name is not None else effective_profile
    if target_profile not in global_cfg.profiles:
        known = ", ".join(sorted(global_cfg.profiles))
        raise ConfigError(f"Unknown model profile '{target_profile}'. Available: {known}")

    updates = _collect_role_updates(router=router, coder=coder, heavy=heavy, embed_model=embed_model)
    if verify_installed:
        _verify_models_installed(global_cfg, updates, client)

    old_profile = global_cfg.profile(target_profile)
    new_embed = updates.get("embed_model")
    old_part = (canonical_ollama_tag(old_profile.embed_model), prefix_scheme_for_model(old_profile.embed_model))
    new_part = (
        (canonical_ollama_tag(new_embed), prefix_scheme_for_model(new_embed)) if new_embed is not None else old_part
    )
    cache_partition_changed = bool(
        new_embed is not None and target_profile == effective_profile and new_part != old_part
    )
    cache_notice: str | None = None
    if cache_partition_changed:
        active_entries = cache_stats(root)["active_partition_entries"]
        cache_notice = (
            f"Embedding partition switched to {new_part[0]} ({new_part[1]});"
            f" prior partition remains stored ({active_entries} entries at HEAD)."
        )

    save_profile_selection(
        target_profile,
        router=updates.get("router"),
        coder=updates.get("coder"),
        heavy=updates.get("heavy"),
        embed_model=updates.get("embed_model"),
        set_default=set_default,
    )
    updated_profile = load_global_config().profile(target_profile)
    return {
        "profile": target_profile,
        "updated": updates,
        "models": {
            "router": updated_profile.router,
            "coder": updated_profile.coder,
            "heavy": updated_profile.heavy,
            "embed_model": updated_profile.embed_model,
        },
        "verified_installed": verify_installed,
        "cache_partition_changed": cache_partition_changed,
        "cache_notice": cache_notice,
    }
