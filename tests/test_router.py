from __future__ import annotations

import pytest

from aiorch.config import ProviderConfig, RoutingConfig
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
