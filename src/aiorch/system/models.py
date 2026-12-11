"""On-demand local model discovery and safe profile switching (D5-safe)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from aiorch.cache.semantic import cache_stats, prefix_scheme_for_model
from aiorch.compress.backend import (
    LocalRuntime,
    LocalRuntimeError,
    build_capabilities,
    canonical_model_id,
)
from aiorch.compress.service import make_embed_runtime, make_runtime, resolve_active_profile
from aiorch.config import (
    _MODEL_NAME_RE,
    ConfigError,
    GlobalConfig,
    load_global_config,
    resolve_embed_runtime,
    resolve_runtime_url,
    save_profile_selection,
)
from aiorch.system.recommender import catalog_suggestions

_EMBED_HINTS: tuple[str, ...] = ("embed", "minilm", "bge", "e5-")
_SUGGESTION_ROLES: tuple[Literal["router", "coder", "embed_model"], ...] = ("router", "coder", "embed_model")


def is_embed_model(tag: str) -> bool:
    """Return True when a model tag matches known embedding-model naming hints."""
    low = tag.lower()
    return any(hint in low for hint in _EMBED_HINTS)


def _make_probe_client(cfg: GlobalConfig) -> LocalRuntime | None:
    """1-arg probe client factory (seam preserved for tests)."""
    return make_runtime(
        cfg,
        connect_timeout=min(2.0, cfg.ollama.connect_timeout_s),
        read_timeout=2.0,
    )


def _make_embed_probe_client(cfg: GlobalConfig) -> tuple[str, LocalRuntime] | None:
    return make_embed_runtime(
        cfg,
        connect_timeout=min(2.0, cfg.ollama.connect_timeout_s),
        read_timeout=2.0,
    )


def _fetch_inventory(cfg: GlobalConfig, client: LocalRuntime | None) -> tuple[bool, str | None, list[str], list[str]]:
    owns_client = client is None
    active = client if client is not None else _make_probe_client(cfg)
    if active is None:
        return False, None, [], []
    try:
        try:
            installed = active.list_models()
        except LocalRuntimeError as exc:
            return False, str(exc), [], []
        caps = getattr(active, "capabilities", None)
        if caps is not None and not caps.can_inspect_loaded:
            return True, None, installed, []
        try:
            loaded = active.loaded_models()
        except LocalRuntimeError:
            loaded = set()
        return True, None, installed, sorted(loaded)
    finally:
        if owns_client:
            active.close()


def _fetch_embed_inventory(cfg: GlobalConfig) -> tuple[bool | None, str | None, list[str]]:
    built = _make_embed_probe_client(cfg)
    if built is None:
        return None, None, []
    eff_backend, active = built
    try:
        models = active.list_models()
    except LocalRuntimeError as exc:
        return False, str(exc), []
    finally:
        active.close()
    filtered = models if eff_backend == "openai_compat" else [tag for tag in models if is_embed_model(tag)]
    return True, None, filtered


def _probe_inventories(
    cfg: GlobalConfig,
    *,
    backend: str,
    check_live: bool,
    has_embed: bool,
    is_split: bool,
    client: LocalRuntime | None,
) -> tuple[bool, str | None, list[str], list[str], bool | None, str | None, list[str]]:
    if not check_live:
        return False, None, [], [], None, None, []
    if backend == "none" and client is None:
        reachable, error, installed, loaded = False, None, [], []
    else:
        reachable, error, installed, loaded = _fetch_inventory(cfg, client)
    if is_split and client is None:
        embed_reachable, embed_error, split_embed_models = _fetch_embed_inventory(cfg)
    else:
        embed_reachable = reachable if has_embed else None
        embed_error = error if has_embed else None
        split_embed_models = []
    return reachable, error, installed, loaded, embed_reachable, embed_error, split_embed_models


def _build_suggestions(can_pull: bool, installed: list[str], backend: str) -> dict[str, list[dict[str, object]]]:
    if not can_pull:
        return {role: [] for role in _SUGGESTION_ROLES}
    installed_canon = {canonical_model_id(tag, backend) for tag in installed}
    return {
        role: [
            {
                **item,
                "installed": canonical_model_id(str(item["tag"]), backend) in installed_canon,
                "pull_command": f"ollama pull {item['tag']}",
            }
            for item in catalog_suggestions(role)
        ]
        for role in _SUGGESTION_ROLES
    }


def probe_local_models(
    root: Path,
    *,
    check_ollama: bool = True,
    client: LocalRuntime | None = None,
    cfg: GlobalConfig | None = None,
) -> dict[str, object]:
    """Inspect active profile models plus optional 2-second runtime inventory (zero GPU subprocesses)."""
    global_cfg = cfg or load_global_config()
    profile_name, profile, profile_source = resolve_active_profile(root, global_cfg=global_cfg)
    backend = global_cfg.local_runtime.backend
    base_url = resolve_runtime_url(global_cfg)
    embed_spec = resolve_embed_runtime(global_cfg)
    embed_backend = embed_spec[0] if embed_spec is not None else "disabled"
    embed_base_url = embed_spec[1] if embed_spec is not None else ""
    is_split = embed_spec is not None and (embed_spec[0] != backend or embed_spec[1] != base_url)

    reachable, error, installed, loaded, embed_reachable, embed_error, split_embed_models = _probe_inventories(
        global_cfg,
        backend=backend,
        check_live=check_ollama,
        has_embed=embed_spec is not None,
        is_split=is_split,
        client=client,
    )

    chat_models = [tag for tag in installed if not is_embed_model(tag)]
    if is_split:
        embed_models = split_embed_models
    elif embed_spec is None:
        embed_models = []
    elif embed_backend == "openai_compat":
        embed_models = list(installed)
    else:
        embed_models = [tag for tag in installed if is_embed_model(tag)]

    caps = build_capabilities(global_cfg, installed_count=len(installed), split_embed_count=len(split_embed_models))

    return {
        "active_profile": profile_name,
        "profile_source": profile_source,
        "ollama_base_url": base_url,
        "backend": backend,
        "base_url": base_url,
        "embed_backend": embed_backend,
        "embed_base_url": embed_base_url,
        "reachable": reachable,
        "error": error,
        "embed_reachable": embed_reachable,
        "embed_error": embed_error,
        "capabilities": caps.to_dict(),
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
        "suggestions": _build_suggestions(caps.can_pull, installed, backend),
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


def _query_runtime_models(active: LocalRuntime, url: str) -> list[str]:
    try:
        return active.list_models()
    except LocalRuntimeError as exc:
        target = url or active.base_url
        raise ConfigError(f"Cannot verify installed models against {target}: {exc}") from exc


def _assert_models_served(
    values: list[str],
    raw_listed: list[str],
    *,
    backend: str,
    url: str,
    role_label: str,
) -> None:
    if backend == "openai_compat" and len(raw_listed) <= 1:
        raise ConfigError(
            f"OpenAI-compatible endpoint {url} exposes {len(raw_listed)} server-pinned model(s);"
            f" pass --force to update {role_label} manually."
        )
    installed = {canonical_model_id(tag, backend) for tag in raw_listed}
    for val in values:
        if canonical_model_id(val, backend) not in installed:
            if backend == "ollama":
                raise ConfigError(f"Model '{val}' is not installed in Ollama. Run: ollama pull {val}")
            raise ConfigError(f"Model '{val}' is not served on {url}.")


def _verify_chat_updates(
    cfg: GlobalConfig,
    chat_updates: dict[str, str],
    client: LocalRuntime | None,
) -> list[str] | None:
    if not chat_updates:
        return None
    backend = cfg.local_runtime.backend
    base_url = resolve_runtime_url(cfg)
    if backend == "none" and client is None:
        raise ConfigError("Local LLM backend is disabled ('none'); pass --force to pin profile labels manually.")
    if client is not None:
        raw_listed = _query_runtime_models(client, client.base_url)
    else:
        active = _make_probe_client(cfg)
        assert active is not None
        try:
            raw_listed = _query_runtime_models(active, base_url)
        finally:
            active.close()
    _assert_models_served(
        list(chat_updates.values()),
        raw_listed,
        backend=backend,
        url=base_url,
        role_label="chat role(s)",
    )
    return raw_listed


def _verify_embed_update(
    cfg: GlobalConfig,
    embed_val: str,
    client: LocalRuntime | None,
    cached_main: list[str] | None,
) -> None:
    backend = cfg.local_runtime.backend
    base_url = resolve_runtime_url(cfg)
    embed_spec = resolve_embed_runtime(cfg)
    if embed_spec is None and client is None:
        raise ConfigError("Local embeddings are disabled; pass --force to pin embed_model manually.")
    if client is not None:
        eff_embed = embed_spec[0] if embed_spec is not None else backend
        emb_url = embed_spec[1] if embed_spec is not None else client.base_url
        emb_listed = cached_main if cached_main is not None else _query_runtime_models(client, client.base_url)
    else:
        assert embed_spec is not None
        eff_embed, emb_url, _ = embed_spec
        is_split = eff_embed != backend or emb_url != base_url
        if not is_split:
            if cached_main is not None:
                emb_listed = cached_main
            else:
                active = _make_probe_client(cfg)
                assert active is not None
                try:
                    emb_listed = _query_runtime_models(active, base_url)
                finally:
                    active.close()
        else:
            built = _make_embed_probe_client(cfg)
            assert built is not None
            _, emb_active = built
            try:
                emb_listed = _query_runtime_models(emb_active, emb_url)
            finally:
                emb_active.close()
    _assert_models_served([embed_val], emb_listed, backend=eff_embed, url=emb_url, role_label="embed_model")


def _verify_models_installed(cfg: GlobalConfig, updates: dict[str, str], client: LocalRuntime | None) -> None:
    chat_updates = {role: val for role, val in updates.items() if role != "embed_model"}
    for role, val in chat_updates.items():
        if is_embed_model(val):
            raise ConfigError(f"Embedding model '{val}' cannot be assigned to chat role '{role}'.")
    cached_main = _verify_chat_updates(cfg, chat_updates, client)
    if (embed_val := updates.get("embed_model")) is not None:
        _verify_embed_update(cfg, embed_val, client, cached_main)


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
    client: LocalRuntime | None = None,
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
    embed_spec = resolve_embed_runtime(global_cfg)
    new_embed = updates.get("embed_model")
    if embed_spec is None or new_embed is None:
        cache_partition_changed = False
        new_part = ("exact_only", "exact_only")
    else:
        emb_backend = embed_spec[0]
        old_part = (
            canonical_model_id(old_profile.embed_model, emb_backend),
            prefix_scheme_for_model(old_profile.embed_model),
        )
        new_part = (canonical_model_id(new_embed, emb_backend), prefix_scheme_for_model(new_embed))
        cache_partition_changed = target_profile == effective_profile and new_part != old_part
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
