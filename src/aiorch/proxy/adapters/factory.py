"""Build the adapter map from global config (+ injectable transports for tests)."""

from __future__ import annotations

import sys

import httpx

from aiorch.config import GlobalConfig
from aiorch.proxy.adapters.anthropic import ANTHROPIC_API_URL, AnthropicAdapter
from aiorch.proxy.adapters.base import ProviderAdapter
from aiorch.proxy.adapters.openai_compat import OpenAICompatAdapter
from aiorch.proxy.credentials import api_key_for

GEMINI_OPENAI_URL = "https://generativelanguage.googleapis.com/v1beta/openai"


def build_adapters(
    cfg: GlobalConfig, *, transports: dict[str, httpx.BaseTransport] | None = None
) -> dict[str, ProviderAdapter]:
    transports = transports or {}
    adapters: dict[str, ProviderAdapter] = {}

    # Local Ollama is always available as provider "local". Client-requested
    # model names pass through (e.g. "llama3.2:latest"); otherwise the active
    # profile's coder model is the default Tier 1 target.
    profile = cfg.profile()
    adapters["local"] = OpenAICompatAdapter(
        name="local",
        base_url=cfg.ollama.base_url.rstrip("/") + "/v1",
        model=profile.coder,
        prefer_requested_model=True,
        transport=transports.get("local"),
    )

    for name, provider in sorted(cfg.providers.items(), key=lambda kv: kv[1].priority):
        transport = transports.get(name)
        if provider.adapter == "anthropic":
            env_var = provider.api_key_env or "ANTHROPIC_API_KEY"
            key = api_key_for(env_var)
            if not key and transport is None and not provider.base_url:
                print(f"ai-wrap: skipping provider '{name}' (missing API key {env_var})", file=sys.stderr)
                continue
            adapters[name] = AnthropicAdapter(
                name=name,
                base_url=provider.base_url or ANTHROPIC_API_URL,
                model=provider.model,
                api_key=key,
                transport=transport,
            )
        elif provider.adapter == "gemini":
            env_var = provider.api_key_env or "GEMINI_API_KEY"
            key = api_key_for(env_var)
            if not key and transport is None and not provider.base_url:
                print(f"ai-wrap: skipping provider '{name}' (missing API key {env_var})", file=sys.stderr)
                continue
            adapters[name] = OpenAICompatAdapter(
                name=name,
                base_url=provider.base_url or GEMINI_OPENAI_URL,
                model=provider.model,
                api_key=key,
                transport=transport,
            )
        elif provider.adapter == "ollama":
            adapters[name] = OpenAICompatAdapter(
                name=name,
                base_url=provider.base_url,
                model=provider.model,
                prefer_requested_model=True,
                transport=transport,
            )
        else:
            raise ValueError(f"Unknown adapter '{provider.adapter}' for provider '{name}'")
    return adapters
