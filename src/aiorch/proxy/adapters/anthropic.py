"""Anthropic Messages API <-> OpenAI chat.completions translation.

The only provider without an OpenAI-compatible endpoint, so it gets a focused
translator instead of a dependency tree. Covers: system/developer prompts, role
mapping, consecutive tool_result coalescing, base64 images, ``tools``/``tool_choice``,
assistant ``tool_calls`` <-> ``tool_use`` blocks, ``stop_sequences``, cache token
usage accounting, and full SSE event translation (including ``error`` events).
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

import httpx

from aiorch.proxy.adapters.base import DEFAULT_TIMEOUT, AdapterResult, extract_rate_limit_headers

ANTHROPIC_API_URL = "https://api.anthropic.com"
ANTHROPIC_VERSION = "2023-06-01"
FINISH_MAP = {"end_turn": "stop", "stop_sequence": "stop", "tool_use": "tool_calls", "max_tokens": "length"}
_DATA_URI_RE = re.compile(r"^data:([^;]+);base64,(.+)$", re.DOTALL)


def _text_of(content: object) -> str:
    if isinstance(content, str):
        return content
    parts = [
        str(part.get("text", ""))
        for part in (content or [])  # type: ignore[union-attr]
        if isinstance(part, dict) and part.get("type") == "text"
    ]
    return "\n".join(p for p in parts if p)


def _content_blocks(content: object) -> list[dict]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    blocks: list[dict] = []
    for part in content or []:  # type: ignore[union-attr]
        if not isinstance(part, dict):
            continue
        ptype = part.get("type")
        if ptype == "text":
            text = str(part.get("text", ""))
            if text:
                blocks.append({"type": "text", "text": text})
        elif ptype == "image_url":
            url = str((part.get("image_url") or {}).get("url", ""))
            match = _DATA_URI_RE.match(url)
            if match:
                blocks.append(
                    {
                        "type": "image",
                        "source": {"type": "base64", "media_type": match.group(1), "data": match.group(2)},
                    }
                )
    return blocks


def _assistant_blocks(msg: dict) -> list[dict]:
    blocks = _content_blocks(msg.get("content"))
    for call in msg.get("tool_calls") or []:
        fn = call.get("function", {})
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except json.JSONDecodeError:
            args = {}
        if not isinstance(args, dict):
            args = {"value": args}
        blocks.append({"type": "tool_use", "id": call.get("id", ""), "name": fn.get("name", ""), "input": args})
    return blocks


def _append_user_blocks(messages: list[dict], blocks: list[dict]) -> None:
    if not blocks:
        return
    if messages and messages[-1]["role"] == "user":
        prev = messages[-1]["content"]
        if isinstance(prev, str):
            prev = [{"type": "text", "text": prev}] if prev else []
        messages[-1]["content"] = [*prev, *blocks]
    else:
        messages.append({"role": "user", "content": blocks})


def _translate_tools(payload: dict) -> tuple[list[dict], dict | None]:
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
    if not tools or choice == "none":
        return [], None
    mapped_choice: dict | None = None
    if choice == "auto":
        mapped_choice = {"type": "auto"}
    elif choice == "required":
        mapped_choice = {"type": "any"}
    elif isinstance(choice, dict) and choice.get("function"):
        mapped_choice = {"type": "tool", "name": choice["function"].get("name", "")}
    return tools, mapped_choice


def _translate_messages(raw_messages: list[dict]) -> tuple[list[str], list[dict]]:
    system_parts: list[str] = []
    messages: list[dict] = []
    last_idx = len(raw_messages) - 1
    for idx, msg in enumerate(raw_messages):
        role = msg.get("role")
        if role in ("system", "developer"):
            if text := _text_of(msg.get("content")):
                system_parts.append(text)
        elif role == "tool":
            _append_user_blocks(
                messages,
                [
                    {
                        "type": "tool_result",
                        "tool_use_id": msg.get("tool_call_id", ""),
                        "content": _text_of(msg.get("content")),
                    }
                ],
            )
        elif role == "user":
            blocks = _content_blocks(msg.get("content"))
            _append_user_blocks(messages, blocks or [{"type": "text", "text": ""}])
        elif role == "assistant":
            blocks = _assistant_blocks(msg)
            if blocks or idx == last_idx:
                messages.append({"role": "assistant", "content": blocks or ""})
    return system_parts, messages


def to_anthropic_request(payload: dict, model: str, *, stream: bool, default_max_tokens: int = 4096) -> dict:
    system_parts, messages = _translate_messages(payload.get("messages", []))
    body: dict = {
        "model": model,
        "max_tokens": payload.get("max_tokens") or payload.get("max_completion_tokens") or default_max_tokens,
        "messages": messages,
        "stream": stream,
    }
    if system_parts:
        body["system"] = "\n\n".join(system_parts)
    for key in ("temperature", "top_p"):
        if payload.get(key) is not None:
            body[key] = payload[key]
    stop = payload.get("stop")
    if isinstance(stop, str) and stop:
        body["stop_sequences"] = [stop]
    elif isinstance(stop, list) and any(stop):
        body["stop_sequences"] = [str(s) for s in stop if s]

    tools, tool_choice = _translate_tools(payload)
    if tools:
        body["tools"] = tools
        if tool_choice is not None:
            body["tool_choice"] = tool_choice
    return body


def _prompt_tokens(usage: dict) -> int:
    return (
        int(usage.get("input_tokens", 0) or 0)
        + int(usage.get("cache_creation_input_tokens", 0) or 0)
        + int(usage.get("cache_read_input_tokens", 0) or 0)
    )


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
    prompt = _prompt_tokens(usage)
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


@dataclass
class _SseState:
    model: str
    message_id: str = ""
    input_tokens: int = 0
    tool_index_by_block: dict[int, int] = field(default_factory=dict)
    tool_count: int = 0


def _sse_block_start(event: dict, state: _SseState) -> list[bytes]:
    block = event.get("content_block", {})
    if block.get("type") != "tool_use":
        return []
    idx = state.tool_count
    state.tool_count += 1
    state.tool_index_by_block[int(event.get("index", 0))] = idx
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
    return [_chunk(id_=state.message_id, model=state.model, delta=delta)]


def _sse_block_delta(event: dict, state: _SseState) -> list[bytes]:
    delta = event.get("delta", {})
    if delta.get("type") == "text_delta":
        return [_chunk(id_=state.message_id, model=state.model, delta={"content": delta.get("text", "")})]
    if delta.get("type") == "input_json_delta":
        idx = state.tool_index_by_block.get(int(event.get("index", 0)), 0)
        tool_delta = {"tool_calls": [{"index": idx, "function": {"arguments": delta.get("partial_json", "")}}]}
        return [_chunk(id_=state.message_id, model=state.model, delta=tool_delta)]
    return []


def _translate_sse_event(event: dict, state: _SseState) -> tuple[list[bytes], bool]:
    etype = event.get("type")
    if etype == "message_start":
        msg = event.get("message", {})
        state.message_id = msg.get("id", "")
        state.input_tokens = _prompt_tokens(msg.get("usage") or {})
        return [_chunk(id_=state.message_id, model=state.model, delta={"role": "assistant", "content": ""})], False
    if etype == "content_block_start":
        return _sse_block_start(event, state), False
    if etype == "content_block_delta":
        return _sse_block_delta(event, state), False
    if etype == "message_delta":
        stop = (event.get("delta") or {}).get("stop_reason")
        usage = event.get("usage") or {}
        prompt = _prompt_tokens(usage) or state.input_tokens
        output = int(usage.get("output_tokens", 0) or 0)
        openai_usage = (
            {"prompt_tokens": prompt, "completion_tokens": output, "total_tokens": prompt + output} if usage else None
        )
        frame = _chunk(id_=state.message_id, model=state.model, finish=FINISH_MAP.get(stop, "stop"), usage=openai_usage)
        return [frame], False
    if etype == "error":
        err = event.get("error") or {"message": "upstream stream error"}
        return [f"data: {json.dumps({'error': err})}\n\n".encode(), b"data: [DONE]\n\n"], True
    if etype == "message_stop":
        return [b"data: [DONE]\n\n"], True
    return [], False


def anthropic_sse_to_openai(lines: Iterable[str], model: str) -> Iterator[bytes]:
    """Anthropic Messages SSE -> OpenAI chat.completion.chunk SSE bytes."""
    state = _SseState(model=model)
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
        frames, done = _translate_sse_event(event, state)
        yield from frames
        if done:
            return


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
        upstream_model = self._upstream_model(payload)
        body = to_anthropic_request(payload, upstream_model, stream=False)
        resp = self._client.post("/v1/messages", json=body)
        if resp.status_code == 200:
            try:
                data = to_openai_response(resp.json(), upstream_model)
                status = 200
            except ValueError:
                data = {"error": {"message": "Invalid JSON from Anthropic"}}
                status = 502
        else:
            data = {"error": {"message": resp.text[:400]}}
            status = resp.status_code
        return AdapterResult(
            status=status,
            json_body=data,
            retry_after=resp.headers.get("retry-after"),
            error_excerpt=resp.text[:300],
            closer=resp.close,
            rate_limits=extract_rate_limit_headers(resp.headers),
        )

    def stream(self, payload: dict) -> AdapterResult:
        upstream_model = self._upstream_model(payload)
        body = to_anthropic_request(payload, upstream_model, stream=True)
        request = self._client.build_request("POST", "/v1/messages", json=body)
        resp = self._client.send(request, stream=True)
        limits = extract_rate_limit_headers(resp.headers)
        if resp.status_code != 200:
            excerpt = resp.read().decode("utf-8", errors="replace")[:400]
            retry_after = resp.headers.get("retry-after")
            resp.close()
            return AdapterResult(
                status=resp.status_code, retry_after=retry_after, error_excerpt=excerpt, rate_limits=limits
            )
        return AdapterResult(
            status=200, byte_stream=self._translate(resp, upstream_model), closer=resp.close, rate_limits=limits
        )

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
