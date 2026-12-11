from __future__ import annotations

import json

import httpx

from aiorch.proxy.adapters.anthropic import (
    AnthropicAdapter,
    anthropic_sse_to_openai,
    to_anthropic_request,
    to_openai_response,
)
from aiorch.proxy.adapters.factory import GEMINI_OPENAI_URL
from aiorch.proxy.adapters.openai_compat import OpenAICompatAdapter


def test_anthropic_request_translation_full() -> None:
    payload = {
        "model": "gpt-ignored",
        "max_tokens": 512,
        "temperature": 0.3,
        "messages": [
            {"role": "system", "content": "You are careful."},
            {"role": "user", "content": "Run the tool"},
            {
                "role": "assistant",
                "content": "Calling now",
                "tool_calls": [
                    {"id": "call_1", "type": "function", "function": {"name": "run", "arguments": '{"cmd": "ls"}'}}
                ],
            },
            {"role": "tool", "tool_call_id": "call_1", "content": "file.txt"},
        ],
        "tools": [
            {"type": "function", "function": {"name": "run", "description": "Run", "parameters": {"type": "object"}}}
        ],
        "tool_choice": "required",
    }
    body = to_anthropic_request(payload, "claude-test", stream=True)
    assert body["model"] == "claude-test"
    assert body["max_tokens"] == 512
    assert body["stream"] is True
    assert body["system"] == "You are careful."
    assert body["tool_choice"] == {"type": "any"}
    assert body["tools"][0]["name"] == "run"
    assert body["tools"][0]["input_schema"] == {"type": "object"}
    assistant = body["messages"][1]
    assert assistant["content"][0] == {"type": "text", "text": "Calling now"}
    assert assistant["content"][1]["type"] == "tool_use"
    assert assistant["content"][1]["input"] == {"cmd": "ls"}
    tool_result = body["messages"][2]
    assert tool_result["role"] == "user"
    assert tool_result["content"][0]["type"] == "tool_result"
    assert tool_result["content"][0]["tool_use_id"] == "call_1"


def test_anthropic_response_translation() -> None:
    data = {
        "id": "msg_1",
        "model": "claude-test",
        "content": [
            {"type": "text", "text": "I'll run it."},
            {"type": "tool_use", "id": "tu_1", "name": "run", "input": {"cmd": "ls"}},
        ],
        "stop_reason": "tool_use",
        "usage": {"input_tokens": 10, "output_tokens": 4},
    }
    out = to_openai_response(data, "claude-test")
    choice = out["choices"][0]
    assert choice["message"]["content"] == "I'll run it."
    assert choice["message"]["tool_calls"][0]["function"]["name"] == "run"
    assert json.loads(choice["message"]["tool_calls"][0]["function"]["arguments"]) == {"cmd": "ls"}
    assert choice["finish_reason"] == "tool_calls"
    assert out["usage"] == {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14}


def test_anthropic_sse_translation() -> None:
    events = [
        {"type": "message_start", "message": {"id": "msg_9", "usage": {"input_tokens": 7}}},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Hel"}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "lo"}},
        {"type": "content_block_start", "index": 1, "content_block": {"type": "tool_use", "id": "tu_2", "name": "run"}},
        {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": '{"cmd":'}},
        {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": ' "ls"}'}},
        {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 5}},
        {"type": "message_stop"},
    ]
    lines = [f"data: {json.dumps(e)}" for e in events]
    raw = b"".join(anthropic_sse_to_openai(lines, "claude-test"))
    assert raw.endswith(b"data: [DONE]\n\n")
    chunks = [
        json.loads(line.removeprefix("data: ")) for line in raw.decode().splitlines() if line.startswith("data: {")
    ]
    deltas = [c["choices"][0]["delta"] for c in chunks]
    assert deltas[0]["role"] == "assistant"
    assert "".join(d.get("content", "") for d in deltas) == "Hello"
    tool_deltas = [d for d in deltas if "tool_calls" in d]
    assert tool_deltas[0]["tool_calls"][0]["id"] == "tu_2"
    args = "".join(d["tool_calls"][0]["function"].get("arguments", "") for d in tool_deltas)
    assert json.loads(args) == {"cmd": "ls"}
    final = chunks[-1]
    assert final["choices"][0]["finish_reason"] == "tool_calls"
    assert final["usage"] == {"prompt_tokens": 7, "completion_tokens": 5, "total_tokens": 12}


def test_openai_compat_complete_and_stream_status() -> None:
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        if seen["body"].get("stream"):
            return httpx.Response(429, json={"error": "slow down"}, headers={"retry-after": "7"})
        return httpx.Response(
            200,
            json={
                "id": "x",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
            },
        )

    adapter = OpenAICompatAdapter(
        name="gemini",
        base_url="https://example.test/v1beta/openai",
        model="gemini-test",
        api_key="secret",
        transport=httpx.MockTransport(handler),
    )
    result = adapter.complete({"model": "client-model", "messages": []})
    assert result.status == 200
    assert seen["auth"] == "Bearer secret"
    assert seen["body"]["model"] == "gemini-test"  # provider model overrides client model
    assert result.json_body["choices"][0]["message"]["content"] == "ok"

    # Pre-stream contract: non-200 status is known before any bytes are streamed.
    streamed = adapter.stream({"model": "client-model", "messages": []})
    assert streamed.status == 429
    assert streamed.byte_stream is None
    assert streamed.retry_after == "7"
    assert seen["body"]["stream_options"] == {"include_usage": True}
    adapter.close()


def test_anthropic_coalesces_parallel_tool_results_and_extras() -> None:
    payload = {
        "model": "claude",
        "stop": "DONE",
        "messages": [
            {"role": "developer", "content": "Dev instruction."},
            {"role": "user", "content": [{"type": "text", "text": "Inspect"}]},
            {"role": "assistant", "content": None},  # empty non-final assistant turn -> dropped
            {"role": "user", "content": "Call tools"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {"id": "c1", "type": "function", "function": {"name": "a", "arguments": '{"x": 1}'}},
                    {"id": "c2", "type": "function", "function": {"name": "b", "arguments": "[1,2]"}},
                ],
            },
            {"role": "tool", "tool_call_id": "c1", "content": "res1"},
            {"role": "tool", "tool_call_id": "c2", "content": "res2"},
        ],
    }
    body = to_anthropic_request(payload, "claude-test", stream=False)
    assert body["system"] == "Dev instruction."
    assert body["stop_sequences"] == ["DONE"]
    # Adjacent user messages before assistant and consecutive tool results must merge cleanly.
    roles = [m["role"] for m in body["messages"]]
    assert roles == ["user", "assistant", "user"]
    assert [b["type"] for b in body["messages"][2]["content"]] == ["tool_result", "tool_result"]
    assert body["messages"][1]["content"][1]["input"] == {"value": [1, 2]}


def test_anthropic_cache_tokens_sse_error_and_invalid_json() -> None:
    data = {
        "id": "m2",
        "content": [{"type": "text", "text": "ok"}],
        "stop_reason": "end_turn",
        "usage": {
            "input_tokens": 10,
            "cache_creation_input_tokens": 20,
            "cache_read_input_tokens": 30,
            "output_tokens": 5,
        },
    }
    out = to_openai_response(data, "claude-test")
    assert out["usage"] == {"prompt_tokens": 60, "completion_tokens": 5, "total_tokens": 65}

    lines = [
        'data: {"type":"message_start","message":{"id":"m3","usage":{"input_tokens":5,"cache_read_input_tokens":15}}}',
        'data: {"type":"error","error":{"type":"overloaded_error","message":"busy"}}',
    ]
    raw = b"".join(anthropic_sse_to_openai(lines, "claude-test"))
    assert b'"overloaded_error"' in raw and raw.endswith(b"data: [DONE]\n\n")

    adapter = AnthropicAdapter(
        model="claude-test",
        api_key="k",
        transport=httpx.MockTransport(lambda req: httpx.Response(200, content=b"<html>bad gateway</html>")),
    )
    res = adapter.complete({"messages": [{"role": "user", "content": "hi"}]})
    assert res.status == 502
    adapter.close()


def test_openai_compat_prefer_requested_model_filters_sentinels_and_cloud() -> None:
    seen_models: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_models.append(json.loads(request.content)["model"])
        return httpx.Response(200, json={"id": "x", "choices": []})

    adapter = OpenAICompatAdapter(
        name="local",
        base_url="http://127.0.0.1:11434/v1",
        model="qwen2.5-coder:1.5b",
        prefer_requested_model=True,
        transport=httpx.MockTransport(handler),
    )
    for requested in ("llama3.2:latest", "auto", "local", "claude-sonnet-4-5", "gemini-2.5-pro", "gpt-4o"):
        adapter.complete({"model": requested, "messages": []})
    adapter.close()

    assert seen_models == [
        "llama3.2:latest",
        "qwen2.5-coder:1.5b",
        "qwen2.5-coder:1.5b",
        "qwen2.5-coder:1.5b",
        "qwen2.5-coder:1.5b",
        "qwen2.5-coder:1.5b",
    ]


def test_openai_compat_adapter_path_preservation_and_model_filters() -> None:
    seen_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.path)
        if json.loads(request.content).get("stream"):
            return httpx.Response(200, content=b'data: {"choices":[{"delta":{"content":"hi"}}]}\ndata: [DONE]\n\n')
        return httpx.Response(200, json={"id": "x", "choices": []})

    gem = OpenAICompatAdapter(
        name="gemini",
        base_url=GEMINI_OPENAI_URL,
        model="gemini-2.5-flash",
        api_key="gk",
        transport=httpx.MockTransport(handler),
    )
    gem.complete({"messages": [{"role": "user", "content": "hi"}]})
    stream_res = gem.stream({"messages": [{"role": "user", "content": "hi"}]})
    assert stream_res.byte_stream is not None
    b"".join(stream_res.byte_stream)
    gem.close()
    assert seen_paths == ["/v1beta/openai/chat/completions", "/v1beta/openai/chat/completions"]

    seen_models: list[str] = []

    def local_handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.path)
        seen_models.append(json.loads(request.content)["model"])
        return httpx.Response(200, json={"id": "x", "choices": []})

    local = OpenAICompatAdapter(
        name="local",
        base_url="http://127.0.0.1:8080/v1",
        model="default-coder",
        prefer_requested_model=True,
        transport=httpx.MockTransport(local_handler),
    )
    for req_model in ("generic", "fast", "Qwen/Qwen2.5-Coder-7B-Instruct", "llama-3.2.gguf"):
        local.complete({"model": req_model, "messages": []})
    local.close()
    assert seen_paths[2:] == ["/v1/chat/completions"] * 4
    assert seen_models == [
        "default-coder",
        "default-coder",
        "Qwen/Qwen2.5-Coder-7B-Instruct",
        "llama-3.2.gguf",
    ]
