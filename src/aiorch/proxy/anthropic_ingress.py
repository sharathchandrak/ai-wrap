"""Anthropic Messages API ingress translator for `ai-wrap serve`.

Allows Anthropic-native clients (e.g. Claude Code CLI with ANTHROPIC_BASE_URL)
to send `/v1/messages` and `/v1/messages/count_tokens` requests through
`handle_chat`, gaining preset routing, @tag overrides, handoff injection,
failover cooldowns, and telemetry against any configured OpenAI/Ollama/Anthropic
provider.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field

from aiorch.compress.filtering import estimate_tokens

REVERSE_FINISH_MAP = {
    "stop": "end_turn",
    "length": "max_tokens",
    "tool_calls": "tool_use",
    "content_filter": "end_turn",
}


def _extract_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = [
        str(b.get("text", ""))
        for b in content
        if isinstance(b, dict) and b.get("type") == "text" and b.get("text") is not None
    ]
    return "\n\n".join(p for p in parts if p)


def _anthropic_block_to_openai_part(block: dict) -> dict | None:
    btype = block.get("type")
    if btype == "text":
        return {"type": "text", "text": str(block.get("text", ""))}
    if btype == "image":
        src = block.get("source") or {}
        if src.get("type") == "base64":
            media = src.get("media_type", "image/png")
            data = src.get("data", "")
            return {"type": "image_url", "image_url": {"url": f"data:{media};base64,{data}"}}
    return None


def _convert_user_message(msg: dict, out: list[dict]) -> None:
    content = msg.get("content")
    if isinstance(content, str):
        out.append({"role": "user", "content": content})
        return
    if not isinstance(content, list):
        out.append({"role": "user", "content": ""})
        return

    parts: list[dict] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "tool_result":
            out.append(
                {
                    "role": "tool",
                    "tool_call_id": str(block.get("tool_use_id", "")),
                    "content": _extract_text(block.get("content")),
                }
            )
            continue
        converted = _anthropic_block_to_openai_part(block)
        if converted is not None:
            parts.append(converted)

    if not parts:
        return
    if all(p["type"] == "text" for p in parts):
        out.append({"role": "user", "content": "\n".join(p["text"] for p in parts)})
    else:
        out.append({"role": "user", "content": parts})


def _convert_assistant_message(msg: dict, out: list[dict]) -> None:
    content = msg.get("content")
    if isinstance(content, str):
        out.append({"role": "assistant", "content": content})
        return
    text_parts: list[str] = []
    tool_calls: list[dict] = []
    for block in content or []:
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "text":
            text_parts.append(str(block.get("text", "")))
        elif btype == "tool_use":
            tool_calls.append(
                {
                    "id": str(block.get("id", "")),
                    "type": "function",
                    "function": {
                        "name": str(block.get("name", "")),
                        "arguments": json.dumps(block.get("input") or {}),
                    },
                }
            )
    assistant_msg: dict = {"role": "assistant", "content": "\n".join(text_parts) if text_parts else None}
    if tool_calls:
        assistant_msg["tool_calls"] = tool_calls
    out.append(assistant_msg)


def _convert_tools(payload: dict) -> tuple[list[dict], object]:
    tools = []
    for tool in payload.get("tools") or []:
        if not isinstance(tool, dict):
            continue
        tools.append(
            {
                "type": "function",
                "function": {
                    "name": str(tool.get("name", "")),
                    "description": str(tool.get("description", "")),
                    "parameters": tool.get("input_schema") or {"type": "object", "properties": {}},
                },
            }
        )
    tc = payload.get("tool_choice")
    mapped_choice: object = None
    if isinstance(tc, dict):
        t = tc.get("type")
        if t == "auto":
            mapped_choice = "auto"
        elif t == "any":
            mapped_choice = "required"
        elif t == "none":
            mapped_choice = "none"
        elif t == "tool" and tc.get("name"):
            mapped_choice = {"type": "function", "function": {"name": str(tc["name"])}}
    return tools, mapped_choice


def _convert_messages_list(raw_messages: object) -> list[dict]:
    messages: list[dict] = []
    for msg in raw_messages or []:  # type: ignore[union-attr]
        if not isinstance(msg, dict):
            continue
        if msg.get("role") == "assistant":
            _convert_assistant_message(msg, messages)
        else:
            _convert_user_message(msg, messages)
    return messages


def anthropic_to_openai_request(payload: dict) -> dict:
    """Convert an Anthropic POST /v1/messages body into an OpenAI chat.completions payload."""
    messages: list[dict] = []
    if system_text := _extract_text(payload.get("system")):
        messages.append({"role": "system", "content": system_text})
    messages.extend(_convert_messages_list(payload.get("messages")))

    out: dict = {
        "model": str(payload.get("model", "")),
        "messages": messages,
        "stream": bool(payload.get("stream", False)),
    }
    if payload.get("max_tokens") is not None:
        out["max_tokens"] = payload["max_tokens"]
    for key in ("temperature", "top_p"):
        if payload.get(key) is not None:
            out[key] = payload[key]
    if stops := payload.get("stop_sequences"):
        out["stop"] = stops
    tools, tool_choice = _convert_tools(payload)
    if tools:
        out["tools"] = tools
        if tool_choice is not None:
            out["tool_choice"] = tool_choice
    return out


def _parse_tool_args(raw: object) -> dict:
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(str(raw or "{}"))
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {"value": parsed}


def openai_to_anthropic_response(data: dict, fallback_model: str = "") -> dict:
    """Convert an OpenAI chat.completion JSON response into an Anthropic Message object."""
    choices = data.get("choices") or [{}]
    choice = choices[0] if choices else {}
    msg = choice.get("message") or {}
    blocks: list[dict] = []
    if text := msg.get("content"):
        blocks.append({"type": "text", "text": str(text)})
    for call in msg.get("tool_calls") or []:
        fn = call.get("function") or {}
        blocks.append(
            {
                "type": "tool_use",
                "id": str(call.get("id") or f"toolu_{uuid.uuid4().hex[:12]}"),
                "name": str(fn.get("name", "")),
                "input": _parse_tool_args(fn.get("arguments")),
            }
        )
    if not blocks:
        blocks.append({"type": "text", "text": ""})

    usage = data.get("usage") or {}
    stop_reason = REVERSE_FINISH_MAP.get(str(choice.get("finish_reason") or "stop"), "end_turn")
    return {
        "id": str(data.get("id") or f"msg_{uuid.uuid4().hex[:16]}"),
        "type": "message",
        "role": "assistant",
        "model": str(data.get("model") or fallback_model),
        "content": blocks,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {
            "input_tokens": int(usage.get("prompt_tokens") or 0),
            "output_tokens": int(usage.get("completion_tokens") or 0),
        },
    }


def _sse_event(name: str, payload: dict) -> bytes:
    return f"event: {name}\ndata: {json.dumps(payload)}\n\n".encode()


@dataclass
class _AnthropicStreamState:
    model: str
    message_id: str = field(default_factory=lambda: f"msg_{uuid.uuid4().hex[:16]}")
    started: bool = False
    open_block_idx: int | None = None
    next_block_idx: int = 0
    tool_block_by_call_idx: dict[int, int] = field(default_factory=dict)
    stop_reason: str = "end_turn"
    input_tokens: int = 0
    output_tokens: int = 0

    def ensure_started(self) -> list[bytes]:
        if self.started:
            return []
        self.started = True
        msg = {
            "id": self.message_id,
            "type": "message",
            "role": "assistant",
            "model": self.model,
            "content": [],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {"input_tokens": 0, "output_tokens": 0},
        }
        return [_sse_event("message_start", {"type": "message_start", "message": msg})]

    def close_block(self) -> list[bytes]:
        if self.open_block_idx is None:
            return []
        idx = self.open_block_idx
        self.open_block_idx = None
        return [_sse_event("content_block_stop", {"type": "content_block_stop", "index": idx})]

    def start_block(self, block: dict) -> tuple[int, list[bytes]]:
        frames = self.close_block()
        idx = self.next_block_idx
        self.next_block_idx += 1
        self.open_block_idx = idx
        frames.append(
            _sse_event("content_block_start", {"type": "content_block_start", "index": idx, "content_block": block})
        )
        return idx, frames

    def finish(self) -> list[bytes]:
        frames = self.ensure_started()
        frames.extend(self.close_block())
        frames.append(
            _sse_event(
                "message_delta",
                {
                    "type": "message_delta",
                    "delta": {"stop_reason": self.stop_reason, "stop_sequence": None},
                    "usage": {"output_tokens": self.output_tokens, "input_tokens": self.input_tokens},
                },
            )
        )
        frames.append(_sse_event("message_stop", {"type": "message_stop"}))
        return frames


def _handle_tool_deltas(calls: list[dict], state: _AnthropicStreamState, out: list[bytes]) -> None:
    for call in calls:
        call_idx = int(call.get("index", 0))
        fn = call.get("function") or {}
        if call_idx not in state.tool_block_by_call_idx:
            block = {
                "type": "tool_use",
                "id": str(call.get("id") or f"toolu_{uuid.uuid4().hex[:12]}"),
                "name": str(fn.get("name", "")),
                "input": {},
            }
            block_idx, frames = state.start_block(block)
            state.tool_block_by_call_idx[call_idx] = block_idx
            out.extend(frames)
        block_idx = state.tool_block_by_call_idx[call_idx]
        if partial := fn.get("arguments"):
            out.append(
                _sse_event(
                    "content_block_delta",
                    {
                        "type": "content_block_delta",
                        "index": block_idx,
                        "delta": {"type": "input_json_delta", "partial_json": str(partial)},
                    },
                )
            )


def _process_openai_chunk(obj: dict, state: _AnthropicStreamState) -> tuple[list[bytes], bool]:
    if obj.get("model"):
        state.model = str(obj["model"])
    if obj.get("id"):
        state.message_id = str(obj["id"])
    if err := obj.get("error"):
        return [_sse_event("error", {"type": "error", "error": err})], True

    out = state.ensure_started()
    if usage := obj.get("usage"):
        state.input_tokens = int(usage.get("prompt_tokens") or state.input_tokens)
        state.output_tokens = int(usage.get("completion_tokens") or state.output_tokens)

    choices = obj.get("choices") or []
    if not choices:
        return out, False
    choice = choices[0]
    delta = choice.get("delta") or {}

    if delta.get("content"):
        if state.open_block_idx is None or state.open_block_idx in state.tool_block_by_call_idx.values():
            _, frames = state.start_block({"type": "text", "text": ""})
            out.extend(frames)
        out.append(
            _sse_event(
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": state.open_block_idx,
                    "delta": {"type": "text_delta", "text": str(delta["content"])},
                },
            )
        )
    if calls := delta.get("tool_calls"):
        _handle_tool_deltas(calls, state, out)
    if finish_reason := choice.get("finish_reason"):
        state.stop_reason = REVERSE_FINISH_MAP.get(str(finish_reason), "end_turn")
    return out, False


def _iter_sse_data_lines(byte_stream: Iterator[bytes]) -> Iterator[str]:
    buf = b""
    for chunk in byte_stream:
        buf += chunk
        while b"\n" in buf:
            raw_line, buf = buf.split(b"\n", 1)
            yield raw_line.decode("utf-8", errors="replace").rstrip("\r")
    if buf.strip():
        yield buf.decode("utf-8", errors="replace").rstrip("\r")


def openai_sse_to_anthropic(byte_stream: Iterator[bytes], fallback_model: str = "") -> Iterator[bytes]:
    """Translate OpenAI chat.completion.chunk SSE bytes into Anthropic Messages SSE events."""
    state = _AnthropicStreamState(model=fallback_model)
    for line in _iter_sse_data_lines(byte_stream):
        if not line.startswith("data:"):
            continue
        raw = line[5:].strip()
        if not raw:
            continue
        if raw == "[DONE]":
            yield from state.finish()
            return
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        frames, terminated = _process_openai_chunk(obj, state)
        yield from frames
        if terminated:
            return
    yield from state.finish()


def estimate_messages_tokens(payload: dict) -> int:
    """Fast heuristic token estimate for POST /v1/messages/count_tokens."""
    subset = {k: payload[k] for k in ("system", "messages", "tools") if k in payload}
    return estimate_tokens(json.dumps(subset, ensure_ascii=False))
