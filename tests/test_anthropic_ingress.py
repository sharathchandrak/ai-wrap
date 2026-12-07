from __future__ import annotations

import json

from aiorch.proxy.anthropic_ingress import (
    anthropic_to_openai_request,
    estimate_messages_tokens,
    openai_sse_to_anthropic,
    openai_to_anthropic_response,
)


def test_anthropic_to_openai_request_and_response() -> None:
    req = anthropic_to_openai_request(
        {
            "model": "claude-sonnet-4-5",
            "max_tokens": 1024,
            "system": [{"type": "text", "text": "Be concise", "cache_control": {"type": "ephemeral"}}],
            "stop_sequences": ["END"],
            "tools": [{"name": "read_file", "description": "Read", "input_schema": {"type": "object"}}],
            "tool_choice": {"type": "auto"},
            "messages": [
                {
                    "role": "assistant",
                    "content": [
                        {"type": "text", "text": "Checking"},
                        {"type": "tool_use", "id": "tu_1", "name": "read_file", "input": {"path": "a.py"}},
                    ],
                },
                {
                    "role": "user",
                    "content": [
                        {"type": "tool_result", "tool_use_id": "tu_1", "content": [{"type": "text", "text": "ok"}]},
                        {"type": "text", "text": "@local summarize"},
                    ],
                },
            ],
        }
    )
    assert req["messages"][0] == {"role": "system", "content": "Be concise"}
    assert req["messages"][1]["tool_calls"][0]["function"]["name"] == "read_file"
    assert req["messages"][2] == {"role": "tool", "tool_call_id": "tu_1", "content": "ok"}
    assert req["messages"][3] == {"role": "user", "content": "@local summarize"}
    assert req["stop"] == ["END"]
    assert req["tool_choice"] == "auto"

    resp = openai_to_anthropic_response(
        {
            "id": "chatcmpl-1",
            "model": "qwen2.5-coder:1.5b",
            "choices": [
                {
                    "message": {
                        "content": "Done",
                        "tool_calls": [
                            {"id": "call_1", "function": {"name": "read_file", "arguments": '{"path":"b.py"}'}}
                        ],
                    },
                    "finish_reason": "tool_calls",
                }
            ],
            "usage": {"prompt_tokens": 12, "completion_tokens": 5},
        }
    )
    assert resp["stop_reason"] == "tool_use"
    assert resp["content"][0] == {"type": "text", "text": "Done"}
    assert resp["content"][1] == {"type": "tool_use", "id": "call_1", "name": "read_file", "input": {"path": "b.py"}}
    assert resp["usage"] == {"input_tokens": 12, "output_tokens": 5}
    assert estimate_messages_tokens({"messages": [{"role": "user", "content": "hello world"}]}) > 0


def test_openai_sse_to_anthropic_text_tools_and_error() -> None:
    chunks = [
        (
            b'data: {"id":"c1","model":"m1","choices":[{"delta":{"role":"assistant","content":"Hi "},'
            b'"finish_reason":null}]}\n\n'
        ),
        (
            b'data: {"id":"c1","model":"m1","choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_9",'
            b'"function":{"name":"run","arguments":""}}]},"finish_reason":null}]}\n\n'
        ),
        (
            b'data: {"id":"c1","model":"m1","choices":[{"delta":{"tool_calls":[{"index":0,'
            b'"function":{"arguments":"{\\"ok\\":true}"}}]},"finish_reason":"tool_calls"}],'
            b'"usage":{"prompt_tokens":4,"completion_tokens":3}}\n\n'
        ),
        b"data: [DONE]\n\n",
    ]
    out = b"".join(openai_sse_to_anthropic(iter(chunks), fallback_model="m1")).decode("utf-8")
    assert "event: message_start" in out
    assert '"text": "Hi "' in out
    assert "event: content_block_stop" in out
    assert '"input_json_delta"' in out
    assert '"stop_reason": "tool_use"' in out
    assert "event: message_stop" in out

    err_stream = [f'data: {json.dumps({"error": {"message": "boom"}})}\n\n'.encode()]
    err_out = b"".join(openai_sse_to_anthropic(iter(err_stream), fallback_model="m1")).decode("utf-8")
    assert "event: error" in err_out and "boom" in err_out
