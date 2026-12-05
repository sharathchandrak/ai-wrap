"""Anthropic Messages API <-> OpenAI chat.completions translation.

The only provider without an OpenAI-compatible endpoint, so it gets a focused
translator instead of a dependency tree. Covers: system prompts, role mapping,
``tools``/``tool_choice``, assistant ``tool_calls`` <-> ``tool_use`` blocks,
role=``tool`` <-> ``tool_result``, usage, finish reasons, and full SSE event
translation (text + tool-call argument deltas) with ``[DONE]`` termination.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterable, Iterator

import httpx

from aiorch.proxy.adapters.base import DEFAULT_TIMEOUT, AdapterResult

ANTHROPIC_API_URL = "https://api.anthropic.com"
ANTHROPIC_VERSION = "2023-06-01"
FINISH_MAP = {"end_turn": "stop", "stop_sequence": "stop", "tool_use": "tool_calls", "max_tokens": "length"}


def _text_of(content: object) -> str:
    if isinstance(content, str):
        return content
    parts = []
    for part in content or []:  # type: ignore[union-attr]
        if isinstance(part, dict) and part.get("type") == "text":
            parts.append(str(part.get("text", "")))
    return "\n".join(p for p in parts if p)


def to_anthropic_request(payload: dict, model: str, *, stream: bool, default_max_tokens: int = 4096) -> dict:
    system_parts: list[str] = []
    messages: list[dict] = []
    for msg in payload.get("messages", []):
        role = msg.get("role")
        if role == "system":
            system_parts.append(_text_of(msg.get("content")))
        elif role == "tool":
            messages.append(
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": msg.get("tool_call_id", ""),
                            "content": _text_of(msg.get("content")),
                        }
                    ],
                }
            )
        elif role == "assistant" and msg.get("tool_calls"):
            blocks: list[dict] = []
            text = _text_of(msg.get("content"))
            if text:
                blocks.append({"type": "text", "text": text})
            for call in msg["tool_calls"]:
                fn = call.get("function", {})
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = {}
                blocks.append({"type": "tool_use", "id": call.get("id", ""), "name": fn.get("name", ""), "input": args})
            messages.append({"role": "assistant", "content": blocks})
        elif role in ("user", "assistant"):
            messages.append({"role": role, "content": _text_of(msg.get("content"))})

    body: dict = {
        "model": model,
        "max_tokens": payload.get("max_tokens") or payload.get("max_completion_tokens") or default_max_tokens,
        "messages": messages,
        "stream": stream,
    }
    if any(system_parts):
        body["system"] = "\n\n".join(p for p in system_parts if p)
    for key in ("temperature", "top_p"):
        if payload.get(key) is not None:
            body[key] = payload[key]

    choice = payload.get("tool_choice")
    tools = []
    for tool in payload.get("tools") or []:
        fn = tool.get("function", {})
        tools.append(
            {
                "name": fn.get("name", ""),
                "description": fn.get("description", ""),
                "input_schema": fn.get("parameters") or {"type": "object", "properties": {}},
            }
        )
    if tools and choice != "none":
        body["tools"] = tools
        if choice == "auto":
            body["tool_choice"] = {"type": "auto"}
        elif choice == "required":
            body["tool_choice"] = {"type": "any"}
        elif isinstance(choice, dict) and choice.get("function"):
            body["tool_choice"] = {"type": "tool", "name": choice["function"].get("name", "")}
    return body


def to_openai_response(data: dict, model: str) -> dict:
    text_parts: list[str] = []
    tool_calls: list[dict] = []
    for block in data.get("content", []):
        if block.get("type") == "text":
            text_parts.append(block.get("text", ""))
        elif block.get("type") == "tool_use":
            tool_calls.append(
                {
                    "id": block.get("id", ""),
                    "type": "function",
                    "function": {"name": block.get("name", ""), "arguments": json.dumps(block.get("input") or {})},
                }
            )
    message: dict = {"role": "assistant", "content": "\n".join(text_parts) if text_parts else None}
    if tool_calls:
        message["tool_calls"] = tool_calls
    usage = data.get("usage") or {}
    prompt = int(usage.get("input_tokens", 0) or 0)
    completion = int(usage.get("output_tokens", 0) or 0)
    return {
        "id": data.get("id", ""),
        "object": "chat.completion",
        "created": int(time.time()),
        "model": data.get("model", model),
        "choices": [
            {
                "index": 0,
                "message": message,
                "finish_reason": FINISH_MAP.get(data.get("stop_reason"), "stop"),
            }
        ],
        "usage": {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion},
    }


def _chunk(
    *, id_: str, model: str, delta: dict | None = None, finish: str | None = None, usage: dict | None = None
) -> bytes:
    chunk: dict = {
        "id": id_,
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish}],
    }
    if usage:
        chunk["usage"] = usage
    return f"data: {json.dumps(chunk)}\n\n".encode()


def anthropic_sse_to_openai(lines: Iterable[str], model: str) -> Iterator[bytes]:
    """Anthropic Messages SSE -> OpenAI chat.completion.chunk SSE bytes."""
    message_id = ""
    input_tokens = 0
    tool_index_by_block: dict[int, int] = {}
    tool_count = 0
    for line in lines:
        if not line.startswith("data:"):
            continue
        raw = line[5:].strip()
        if not raw or raw == "[DONE]":
            continue
        try:
            event = json.loads(raw)
        except json.JSONDecodeError:
            continue
        etype = event.get("type")
        if etype == "message_start":
            msg = event.get("message", {})
            message_id = msg.get("id", "")
            input_tokens = int((msg.get("usage") or {}).get("input_tokens", 0) or 0)
            yield _chunk(id_=message_id, model=model, delta={"role": "assistant", "content": ""})
        elif etype == "content_block_start":
            block = event.get("content_block", {})
            if block.get("type") == "tool_use":
                idx = tool_count
                tool_count += 1
                tool_index_by_block[int(event.get("index", 0))] = idx
                delta = {
                    "tool_calls": [
                        {
                            "index": idx,
                            "id": block.get("id", ""),
                            "type": "function",
                            "function": {"name": block.get("name", ""), "arguments": ""},
                        }
                    ]
                }
                yield _chunk(id_=message_id, model=model, delta=delta)
        elif etype == "content_block_delta":
            delta = event.get("delta", {})
            if delta.get("type") == "text_delta":
                yield _chunk(id_=message_id, model=model, delta={"content": delta.get("text", "")})
            elif delta.get("type") == "input_json_delta":
                idx = tool_index_by_block.get(int(event.get("index", 0)), 0)
                yield _chunk(
                    id_=message_id,
                    model=model,
                    delta={"tool_calls": [{"index": idx, "function": {"arguments": delta.get("partial_json", "")}}]},
                )
        elif etype == "message_delta":
            stop = (event.get("delta") or {}).get("stop_reason")
            usage = event.get("usage") or {}
            openai_usage = None
            if usage:
                output = int(usage.get("output_tokens", 0) or 0)
                openai_usage = {
                    "prompt_tokens": input_tokens,
                    "completion_tokens": output,
                    "total_tokens": input_tokens + output,
                }
            yield _chunk(id_=message_id, model=model, finish=FINISH_MAP.get(stop, "stop"), usage=openai_usage)
        elif etype == "message_stop":
            yield b"data: [DONE]\n\n"


class AnthropicAdapter:
    def __init__(
        self,
        *,
        name: str = "claude",
        base_url: str = ANTHROPIC_API_URL,
        model: str,
        api_key: str | None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.name = name
        self.model = model
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers={
                "x-api-key": api_key or "",
                "anthropic-version": ANTHROPIC_VERSION,
                "content-type": "application/json",
            },
            timeout=DEFAULT_TIMEOUT,
            transport=transport,
        )

    def _upstream_model(self, payload: dict) -> str:
        return self.model or str(payload.get("model", ""))

    def complete(self, payload: dict) -> AdapterResult:
        body = to_anthropic_request(payload, self._upstream_model(payload), stream=False)
        resp = self._client.post("/v1/messages", json=body)
        data = (
            to_openai_response(resp.json(), self._upstream_model(payload))
            if resp.status_code == 200
            else {"error": {"message": resp.text[:400]}}
        )
        return AdapterResult(
            status=resp.status_code,
            json_body=data,
            retry_after=resp.headers.get("retry-after"),
            error_excerpt=resp.text[:300],
            closer=resp.close,
        )

    def stream(self, payload: dict) -> AdapterResult:
        body = to_anthropic_request(payload, self._upstream_model(payload), stream=True)
        request = self._client.build_request("POST", "/v1/messages", json=body)
        resp = self._client.send(request, stream=True)
        if resp.status_code != 200:
            excerpt = resp.read().decode("utf-8", errors="replace")[:400]
            retry_after = resp.headers.get("retry-after")
            resp.close()
            return AdapterResult(status=resp.status_code, retry_after=retry_after, error_excerpt=excerpt)
        model = self._upstream_model(payload)
        return AdapterResult(status=200, byte_stream=self._translate(resp, model), closer=resp.close)

    @staticmethod
    def _translate(resp: httpx.Response, model: str) -> Iterator[bytes]:
        try:
            if resp.is_stream_consumed:
                # Eager-body transports (mocks): decode the buffered body instead.
                lines: Iterable[str] = resp.read().decode("utf-8", errors="replace").splitlines()
            else:
                lines = resp.iter_lines()
            yield from anthropic_sse_to_openai(lines, model)
        finally:
            resp.close()

    def close(self) -> None:
        self._client.close()
