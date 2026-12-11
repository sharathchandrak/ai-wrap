from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from aiorch.compress.backend import OpenAICompatBackend
from aiorch.config import GlobalConfig, LocalRuntimeConfig, ModelProfile, ProviderConfig, RoutingConfig
from aiorch.router.rules import (
    RoutingError,
    build_chain,
    classify,
    resolve_forced,
    strip_tags,
)
from aiorch.router.triage import triage


def _payload(text: str, **kwargs) -> dict:
    return {"model": "generic", "messages": [{"role": "user", "content": text}], **kwargs}


def test_strip_tags_string_and_list() -> None:
    clean, forced = strip_tags(_payload("@gemini please refactor this"))
    assert forced == "gemini"
    assert clean["messages"][0]["content"] == "please refactor this"

    payload = {
        "messages": [{"role": "user", "content": [{"type": "text", "text": "@local summarize"}, {"type": "image"}]}]
    }
    clean, forced = strip_tags(payload)
    assert forced == "local"
    assert clean["messages"][0]["content"][0]["text"] == "summarize"
    assert clean["messages"][0]["content"][1] == {"type": "image"}


def test_classify_presets_and_heuristics() -> None:
    assert classify(_payload("anything"), RoutingConfig(preset="max_quality"))[0] == "cloud"
    assert classify(_payload("anything"), RoutingConfig(preset="quota_saver"))[0] == "local"
    assert classify(_payload("refactor the architecture"), RoutingConfig())[0] == "cloud"
    assert classify(_payload("write a docstring for this"), RoutingConfig())[0] == "local"
    # Long, tool-bearing, non-routine prompt: ambiguous -> triage in balanced mode.
    ambiguous = _payload("tell me something interesting " * 30, tools=[{"type": "function"}])
    assert classify(ambiguous, RoutingConfig(preset="balanced"))[0] == "triage"
    assert classify(ambiguous, RoutingConfig(preset="balanced", triage=False))[0] == "cloud"


def test_resolve_forced_and_chains() -> None:
    providers = {
        "claude": ProviderConfig(adapter="anthropic", priority=10),
        "gemini": ProviderConfig(adapter="gemini", priority=20),
    }
    adapters = {"local": object(), "claude": object(), "gemini": object()}
    assert resolve_forced("local", providers, adapters) == "local"
    assert resolve_forced("claude", providers, adapters) == "claude"
    assert resolve_forced("gemini", providers, adapters) == "gemini"
    assert resolve_forced("cloud", providers, adapters) == "claude"
    with pytest.raises(RoutingError):
        resolve_forced("gemini", {}, adapters)
    assert build_chain("cloud", providers, RoutingConfig()) == ["claude", "gemini", "local"]
    assert build_chain("local", providers, RoutingConfig()) == ["local", "claude", "gemini"]
    assert build_chain("cloud", providers, RoutingConfig(local_fallback=False)) == ["claude", "gemini"]


def test_triage_falls_back_to_cloud_when_ollama_down(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    from aiorch.compress.ollama_client import OllamaOfflineError

    def boom():
        raise OllamaOfflineError("down")

    monkeypatch.setattr("aiorch.router.triage.make_client", boom)
    tier, reason = triage(_payload("ambiguous task"), tmp_path)
    assert tier == "cloud"
    assert reason == "triage-unavailable-default-cloud"


def test_latest_tag_wins_and_quota_saver_beats_complex_keywords() -> None:
    payload = {
        "messages": [
            {"role": "user", "content": "@local turn 1"},
            {"role": "assistant", "content": "ok"},
            {"role": "user", "content": "@gemini now refactor"},
        ]
    }
    clean, forced = strip_tags(payload)
    assert forced == "gemini"
    assert clean["messages"][0]["content"] == "turn 1"
    assert clean["messages"][2]["content"] == "now refactor"
    assert classify(_payload("architect and refactor everything"), RoutingConfig(preset="quota_saver"))[0] == "local"

    providers = {
        "claude_low": ProviderConfig(adapter="anthropic", priority=30),
        "claude_high": ProviderConfig(adapter="anthropic", priority=5),
    }
    assert resolve_forced("claude", providers, {"claude_low": object(), "claude_high": object()}) == "claude_high"
    assert resolve_forced("claude", providers, {"claude_low": object()}) == "claude_low"


def test_resident_aware_triage_6gb_avoids_vram_swap(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    from aiorch.compress.ollama_client import OllamaClient

    seen_models: list[str] = []

    def make_transport(loaded_names: list[str]):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/ps":
                return httpx.Response(200, json={"models": [{"name": n} for n in loaded_names]})
            body = json.loads(request.content)
            seen_models.append(body["model"])
            verdict = json.dumps({"tier": "local", "reason": "simple"})
            line = json.dumps({"message": {"role": "assistant", "content": verdict}, "done": True}) + "\n"
            return httpx.Response(200, content=line.encode())

        return httpx.MockTransport(handler)

    cfg = GlobalConfig(
        default_profile="6gb",
        profiles={"6gb": ModelProfile(router="llama3.2:latest", coder="qwen2.5-coder:1.5b", max_loaded_models=1)},
    )
    # 1. Cold VRAM -> skip triage rather than paying 40s load
    monkeypatch.setattr(
        "aiorch.router.triage.OllamaClient",
        lambda *a, **kw: OllamaClient(*a, transport=make_transport([]), **kw),
    )
    tier, reason = triage(_payload("ambiguous"), tmp_path, global_cfg=cfg)
    assert (tier, reason) == ("cloud", "triage-skipped-cold-vram")
    assert seen_models == []

    # 2. Coder resident -> reuse coder without swapping to llama3.2
    monkeypatch.setattr(
        "aiorch.router.triage.OllamaClient",
        lambda *a, **kw: OllamaClient(*a, transport=make_transport(["qwen2.5-coder:1.5b"]), **kw),
    )
    tier, reason = triage(_payload("ambiguous"), tmp_path, global_cfg=cfg)
    assert tier == "local"
    assert seen_models == ["qwen2.5-coder:1.5b"]


def test_triage_disabled_and_openai_compat_and_chain_without_local(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_none = GlobalConfig(local_runtime=LocalRuntimeConfig(backend="none"))
    assert triage(_payload("ambiguous"), tmp_path, global_cfg=cfg_none) == (
        "cloud",
        "triage-disabled-no-local-backend",
    )

    def oai_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "llama-triage.gguf"}]})
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            json={"choices": [{"message": {"content": json.dumps({"tier": "local", "reason": "ok"})}}]},
        )

    cfg_oai = GlobalConfig(
        local_runtime=LocalRuntimeConfig(backend="openai_compat", base_url="http://127.0.0.1:8080"),
        default_profile="6gb",
        profiles={"6gb": ModelProfile(router="llama-triage.gguf", max_loaded_models=1)},
    )
    monkeypatch.setattr(
        "aiorch.router.triage.make_runtime",
        lambda *_a, **_kw: OpenAICompatBackend("http://127.0.0.1:8080", transport=httpx.MockTransport(oai_handler)),
    )
    assert triage(_payload("ambiguous"), tmp_path, global_cfg=cfg_oai) == ("local", "triage:ok")

    providers = {"claude": ProviderConfig(adapter="anthropic", priority=1)}
    routing = RoutingConfig(local_fallback=True)
    assert build_chain("local", providers, routing, adapters={"claude": object()}) == ["claude"]
    assert build_chain("cloud", providers, routing, adapters={"claude": object()}) == ["claude"]
    with pytest.raises(RoutingError, match="@local requested"):
        resolve_forced("local", providers, {"claude": object()})
