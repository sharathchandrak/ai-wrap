from __future__ import annotations

import json

import httpx
import pytest

from aiorch.compress.ollama_client import (
    OLLAMA_CAPABILITIES,
    ModelNotFoundError,
    OllamaClient,
    OllamaError,
    OllamaOfflineError,
    StructuredOutputError,
    _validate_float_vec,
)
from aiorch.compress.schemas import DiffSummary
from tests.conftest import VALID_DIFF_JSON, mock_ollama_client, ndjson


def _client(handler) -> OllamaClient:
    return OllamaClient(transport=httpx.MockTransport(handler))


def test_structured_chat_success_and_stats() -> None:
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "llama3.2:latest"}]})
        payload = json.loads(request.content)
        seen.update(payload)
        half = len(VALID_DIFF_JSON) // 2
        return httpx.Response(200, content=ndjson([VALID_DIFF_JSON[:half], VALID_DIFF_JSON[half:]]))

    client = _client(handler)
    client.ensure_model("llama3.2:latest")
    summary, stats, attempts = client.chat_structured(
        model="llama3.2:latest", system="sys", user="usr", response_model=DiffSummary
    )
    client.close()
    assert attempts == 1
    assert summary.intent == "Add Phase 2 compression"
    assert summary.files[0].path == "app.py"
    assert stats.prompt_tokens == 100
    assert stats.eval_tokens == 42
    assert stats.ttft_ms >= 0 and stats.total_ms >= 0
    assert seen["stream"] is True
    assert seen["format"]["type"] == "object"  # JSON schema mode actually requested


def test_malformed_output_retries_once_then_succeeds() -> None:
    calls = {"n": 0, "systems": []}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        payload = json.loads(request.content)
        calls["systems"].append(payload["messages"][0]["content"])
        content = "this is definitely not json" if calls["n"] == 1 else VALID_DIFF_JSON
        return httpx.Response(200, content=ndjson([content]))

    client = _client(handler)
    summary, _, attempts = client.chat_structured(model="m", system="sys", user="usr", response_model=DiffSummary)
    client.close()
    assert attempts == 2 and calls["n"] == 2
    assert summary.intent == "Add Phase 2 compression"
    assert "previous reply was invalid" in calls["systems"][1]


def test_double_malformed_raises_clean_error() -> None:
    client = mock_ollama_client("still not json")
    with pytest.raises(StructuredOutputError, match="invalid structured output twice"):
        client.chat_structured(model="m", system="s", user="u", response_model=DiffSummary)
    client.close()


def test_connect_error_maps_to_offline() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    client = _client(handler)
    with pytest.raises(OllamaOfflineError, match="Ollama problem"):
        client.chat(model="m", system="s", user="u")
    with pytest.raises(OllamaOfflineError):
        client.ensure_model("m")
    client.close()


def test_read_timeout_mid_generation_maps_to_offline() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("too slow", request=request)

    client = _client(handler)
    with pytest.raises(OllamaOfflineError, match="mid-generation"):
        client.chat(model="m", system="s", user="u")
    client.close()


def test_missing_model_guidance() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"models": [{"name": "other:latest"}]})

    client = _client(handler)
    with pytest.raises(ModelNotFoundError, match="ollama pull"):
        client.ensure_model("llama3.2:latest")
    client.close()


def test_chat_404_maps_to_model_not_found() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": "model 'm' not found"})

    client = _client(handler)
    with pytest.raises(ModelNotFoundError):
        client.chat(model="m", system="s", user="u")
    client.close()


def test_thinking_model_stripping_and_legacy_400_fallback() -> None:
    seen_payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        seen_payloads.append(payload)
        if "think" in payload:
            return httpx.Response(400, json={"error": "unknown field think"})
        wrapped = f"<think>reasoning trace</think>\n```json\n{VALID_DIFF_JSON}\n```"
        return httpx.Response(200, content=ndjson([wrapped]))

    client = _client(handler)
    summary, _, attempts = client.chat_structured(model="qwen3:4b", system="s", user="u", response_model=DiffSummary)
    client.close()
    assert attempts == 1
    assert summary.intent == "Add Phase 2 compression"
    assert len(seen_payloads) == 2
    assert seen_payloads[0]["think"] is False
    assert seen_payloads[0]["options"]["num_predict"] == 1024
    assert "think" not in seen_payloads[1]


def test_ollama_capabilities_ensure_model_return_and_vec_source() -> None:
    def handler(_r: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"models": [{"name": "llama3.2:latest"}]})

    client = _client(handler)
    assert client.capabilities == OLLAMA_CAPABILITIES
    assert client.ensure_model("llama3.2") == "llama3.2:latest"
    client.close()

    with pytest.raises(OllamaError, match="custom source"):
        _validate_float_vec([], source="custom source")
