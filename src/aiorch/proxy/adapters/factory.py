"""Build the adapter map from global config (+ injectable transports for tests)."""

from __future__ import annotations

import sys

import httpx

from aiorch.config import GlobalConfig, ProviderConfig, normalize_openai_v1_url, resolve_runtime_url
from aiorch.proxy.adapters.anthropic import ANTHROPIC_API_URL, AnthropicAdapter
from aiorch.proxy.adapters.base import ProviderAdapter
from aiorch.proxy.adapters.openai_compat import OpenAICompatAdapter
from aiorch.proxy.credentials import api_key_for

GEMINI_OPENAI_URL = "https://generativelanguage.googleapis.com/v1beta/openai"


def _build_local_adapter(
    cfg: GlobalConfig,
    transport: httpx.BaseTransport | None,
) -> OpenAICompatAdapter | None:
    runtime_url = resolve_runtime_url(cfg)
    if cfg.local_runtime.backend == "none" or not runtime_url:
        return None
    profile = cfg.profile()
    key = api_key_for(cfg.local_runtime.api_key_env) if cfg.local_runtime.backend == "openai_compat" else None
    return OpenAICompatAdapter(
        name="local",
        base_url=normalize_openai_v1_url(runtime_url),
        model=profile.coder,
        api_key=key,
        prefer_requested_model=True,
        transport=transport,
    )


def _build_provider_adapter(
    name: str,
    provider: ProviderConfig,
    transport: httpx.BaseTransport | None,
) -> ProviderAdapter | None:
    if provider.adapter == "anthropic":
        env_var = provider.api_key_env or "ANTHROPIC_API_KEY"
        key = api_key_for(env_var)
        if not key and transport is None and not provider.base_url:
            print(f"ai-wrap: skipping provider '{name}' (missing API key {env_var})", file=sys.stderr)
            return None
        return AnthropicAdapter(
            name=name,
            base_url=provider.base_url or ANTHROPIC_API_URL,
            model=provider.model,
            api_key=key,
            transport=transport,
        )
    if provider.adapter == "gemini":
        env_var = provider.api_key_env or "GEMINI_API_KEY"
        key = api_key_for(env_var)
        if not key and transport is None and not provider.base_url:
            print(f"ai-wrap: skipping provider '{name}' (missing API key {env_var})", file=sys.stderr)
            return None
        return OpenAICompatAdapter(
            name=name,
            base_url=provider.base_url or GEMINI_OPENAI_URL,
            model=provider.model,
            api_key=key,
            transport=transport,
        )
    if provider.adapter in {"ollama", "openai_compat"}:
        key = api_key_for(provider.api_key_env) if provider.api_key_env else None
        return OpenAICompatAdapter(
            name=name,
            base_url=normalize_openai_v1_url(provider.base_url),
            model=provider.model,
            api_key=key,
            prefer_requested_model=True,
            transport=transport,
        )
    raise ValueError(f"Unknown adapter '{provider.adapter}' for provider '{name}'")


def build_adapters(
    cfg: GlobalConfig, *, transports: dict[str, httpx.BaseTransport] | None = None
) -> dict[str, ProviderAdapter]:
    transports = transports or {}
    adapters: dict[str, ProviderAdapter] = {}

    if (local := _build_local_adapter(cfg, transports.get("local"))) is not None:
        adapters["local"] = local

    for name, provider in sorted(cfg.providers.items(), key=lambda kv: kv[1].priority):
        if (built := _build_provider_adapter(name, provider, transports.get(name))) is not None:
            adapters[name] = built
    return adapters
