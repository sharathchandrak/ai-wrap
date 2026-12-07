"""Minimal MCP server: JSON-RPC 2.0 over stdio, newline-delimited frames.

Zero new dependencies (ADR Phase 4 / M4.1): covers initialize, ping,
tools/list, tools/call, resources/list, resources/read, prompts/list, prompts/get.

STDOUT HYGIENE (guardrail 1): stdout carries ONLY JSON-RPC frames, one JSON
object per line. Any logging belongs on stderr (the CLI enforces this).
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TextIO

from aiorch import __version__

PROTOCOL_VERSION = "2025-06-18"
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
RESOURCE_NOT_FOUND = -32002

_PARAM_OBJECT_METHODS = {"initialize", "tools/call", "resources/read", "prompts/get"}


@dataclass
class ToolResult:
    text: str
    structured_content: dict | None = None


@dataclass
class ToolDef:
    name: str
    description: str
    input_schema: dict
    handler: Callable[[dict], str | ToolResult]
    annotations: dict | None = None
    meta: dict | None = None

    def spec(self) -> dict:
        out: dict = {"name": self.name, "description": self.description, "inputSchema": self.input_schema}
        if self.annotations is not None:
            out["annotations"] = self.annotations
        if self.meta is not None:
            out["_meta"] = self.meta
        return out


@dataclass
class ResourceDef:
    uri: str
    name: str
    mime_type: str
    handler: Callable[[], str]
    meta: dict | None = None

    def spec(self) -> dict:
        out: dict = {"uri": self.uri, "name": self.name, "mimeType": self.mime_type}
        if self.meta is not None:
            out["_meta"] = self.meta
        return out


@dataclass
class PromptDef:
    name: str
    description: str
    arguments: list[dict]
    handler: Callable[[dict], str]

    def spec(self) -> dict:
        return {"name": self.name, "description": self.description, "arguments": self.arguments}


@dataclass
class McpServer:
    tools: dict[str, ToolDef]
    resources: dict[str, ResourceDef]
    prompts: dict[str, PromptDef] = field(default_factory=dict)
    server_name: str = "ai-wrap"
    version: str = __version__

    @staticmethod
    def _result(msg_id: object, result: dict) -> dict:
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    @staticmethod
    def _error(msg_id: object, code: int, message: str) -> dict:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}

    def _dispatch(self, method: str, msg_id: object, params: dict) -> dict:
        if method == "initialize":
            return self._result(
                msg_id,
                {
                    "protocolVersion": params.get("protocolVersion", PROTOCOL_VERSION),
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                        "prompts": {"listChanged": False},
                    },
                    "serverInfo": {"name": self.server_name, "version": self.version},
                },
            )
        handlers = {
            "ping": lambda: {},
            "tools/list": lambda: {"tools": [t.spec() for t in self.tools.values()]},
            "resources/list": lambda: {"resources": [r.spec() for r in self.resources.values()]},
            "prompts/list": lambda: {"prompts": [p.spec() for p in self.prompts.values()]},
        }
        if method in handlers:
            return self._result(msg_id, handlers[method]())
        if method == "tools/call":
            return self._tools_call(msg_id, params)
        if method == "resources/read":
            return self._resources_read(msg_id, params)
        if method == "prompts/get":
            return self._prompts_get(msg_id, params)
        return self._error(msg_id, METHOD_NOT_FOUND, f"Unknown method: {method}")

    def handle_message(self, message: dict) -> dict | None:
        """One JSON-RPC message in; a response dict out, or None for notifications."""
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return self._error(None, INVALID_REQUEST, "Expected a JSON-RPC 2.0 message")
        method = message.get("method")
        if method is None:
            return self._error(message.get("id"), INVALID_REQUEST, "Missing method")
        if "id" not in message or str(method).startswith("notifications/"):
            return None  # notifications never get a response
        msg_id = message.get("id")
        raw_params = message.get("params")
        if str(method) in _PARAM_OBJECT_METHODS and raw_params is not None and not isinstance(raw_params, dict):
            return self._error(msg_id, INVALID_PARAMS, "params must be a JSON object")
        params: dict = raw_params if isinstance(raw_params, dict) else {}
        return self._dispatch(str(method), msg_id, params)

    def _tools_call(self, msg_id: object, params: dict) -> dict:
        name = params.get("name")
        tool = self.tools.get(str(name))
        if tool is None:
            return self._error(msg_id, METHOD_NOT_FOUND, f"Unknown tool: {name}")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        elif not isinstance(arguments, dict):
            return self._error(msg_id, INVALID_PARAMS, "tools/call arguments must be an object")
        try:
            raw = tool.handler(arguments)
        except Exception as exc:  # tool failures are protocol-level results, not crashes
            return self._result(
                msg_id, {"content": [{"type": "text", "text": f"Error: {exc}"}], "isError": True}
            )
        if isinstance(raw, ToolResult):
            payload: dict = {"content": [{"type": "text", "text": raw.text}], "isError": False}
            if raw.structured_content is not None:
                payload["structuredContent"] = raw.structured_content
            return self._result(msg_id, payload)
        return self._result(msg_id, {"content": [{"type": "text", "text": raw}], "isError": False})

    def _resources_read(self, msg_id: object, params: dict) -> dict:
        uri = str(params.get("uri", ""))
        resource = self.resources.get(uri)
        if resource is None:
            return self._error(msg_id, RESOURCE_NOT_FOUND, f"Unknown resource: {uri}")
        try:
            text = resource.handler()
        except Exception as exc:
            return self._error(msg_id, INTERNAL_ERROR, f"Cannot read {uri}: {exc}")
        content: dict = {"uri": uri, "mimeType": resource.mime_type, "text": text}
        if resource.meta is not None:
            content["_meta"] = resource.meta
        return self._result(msg_id, {"contents": [content]})

    def _prompts_get(self, msg_id: object, params: dict) -> dict:
        name = str(params.get("name", ""))
        prompt = self.prompts.get(name)
        if prompt is None:
            return self._error(msg_id, INVALID_PARAMS, f"Unknown prompt: {name}")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            return self._error(msg_id, INVALID_PARAMS, "prompts/get arguments must be an object")
        try:
            text = prompt.handler(arguments)
        except Exception as exc:
            return self._error(msg_id, INTERNAL_ERROR, f"Cannot render prompt {name}: {exc}")
        return self._result(
            msg_id,
            {
                "description": prompt.description,
                "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
            },
        )

    def serve_stdio(self, stdin: TextIO | None = None, stdout: TextIO | None = None) -> None:
        """Blocking loop: one JSON line in, zero or one JSON line out. Nothing else on stdout."""
        if stdin is None:
            stdin = sys.stdin
            if hasattr(stdin, "reconfigure"):
                stdin.reconfigure(encoding="utf-8", errors="replace")
        if stdout is None:
            stdout = sys.stdout
            if hasattr(stdout, "reconfigure"):
                stdout.reconfigure(encoding="utf-8", errors="replace", newline="\n")
        for line in stdin:
            line = line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError as exc:
                response = self._error(None, PARSE_ERROR, f"Parse error: {exc}")
            else:
                response = self.handle_message(message)
            if response is not None:
                stdout.write(json.dumps(response, separators=(",", ":")) + "\n")
                stdout.flush()
