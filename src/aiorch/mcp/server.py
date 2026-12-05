"""Minimal MCP server: JSON-RPC 2.0 over stdio, newline-delimited frames.

Zero new dependencies (ADR Phase 4 / M4.1): the official SDK resolved cleanly
on Python 3.14 but pulls 17 packages for transports/auth we do not use. This
module covers exactly what a stdio coding-agent client needs: initialize,
ping, tools/list, tools/call, resources/list, resources/read.

STDOUT HYGIENE (guardrail 1): stdout carries ONLY JSON-RPC frames, one JSON
object per line. Any logging belongs on stderr (the CLI enforces this).
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import TextIO

from aiorch import __version__

PROTOCOL_VERSION = "2025-06-18"
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601


@dataclass
class ToolDef:
    name: str
    description: str
    input_schema: dict
    handler: Callable[[dict], str]

    def spec(self) -> dict:
        return {"name": self.name, "description": self.description, "inputSchema": self.input_schema}


@dataclass
class ResourceDef:
    uri: str
    name: str
    mime_type: str
    handler: Callable[[], str]

    def spec(self) -> dict:
        return {"uri": self.uri, "name": self.name, "mimeType": self.mime_type}


@dataclass
class McpServer:
    tools: dict[str, ToolDef]
    resources: dict[str, ResourceDef]
    server_name: str = "ai-wrap"
    version: str = __version__

    @staticmethod
    def _result(msg_id: object, result: dict) -> dict:
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    @staticmethod
    def _error(msg_id: object, code: int, message: str) -> dict:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}

    def handle_message(self, message: dict) -> dict | None:
        """One JSON-RPC message in; a response dict out, or None for notifications."""
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return self._error(None, INVALID_REQUEST, "Expected a JSON-RPC 2.0 message")
        method = message.get("method")
        msg_id = message.get("id")
        if method is None:
            return self._error(msg_id, INVALID_REQUEST, "Missing method")
        if str(method).startswith("notifications/"):
            return None  # notifications never get a response
        if method == "initialize":
            params = message.get("params") or {}
            return self._result(
                msg_id,
                {
                    "protocolVersion": params.get("protocolVersion", PROTOCOL_VERSION),
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                    },
                    "serverInfo": {"name": self.server_name, "version": self.version},
                },
            )
        if method == "ping":
            return self._result(msg_id, {})
        if method == "tools/list":
            return self._result(msg_id, {"tools": [t.spec() for t in self.tools.values()]})
        if method == "tools/call":
            return self._tools_call(msg_id, message.get("params") or {})
        if method == "resources/list":
            return self._result(msg_id, {"resources": [r.spec() for r in self.resources.values()]})
        if method == "resources/read":
            return self._resources_read(msg_id, message.get("params") or {})
        return self._error(msg_id, METHOD_NOT_FOUND, f"Unknown method: {method}")

    def _tools_call(self, msg_id: object, params: dict) -> dict:
        name = params.get("name")
        tool = self.tools.get(str(name))
        if tool is None:
            return self._error(msg_id, METHOD_NOT_FOUND, f"Unknown tool: {name}")
        try:
            text = tool.handler(params.get("arguments") or {})
        except Exception as exc:  # tool failures are protocol-level results, not crashes
            return self._result(
                msg_id, {"content": [{"type": "text", "text": f"Error: {exc}"}], "isError": True}
            )
        return self._result(msg_id, {"content": [{"type": "text", "text": text}], "isError": False})

    def _resources_read(self, msg_id: object, params: dict) -> dict:
        uri = str(params.get("uri", ""))
        resource = self.resources.get(uri)
        if resource is None:
            return self._error(msg_id, METHOD_NOT_FOUND, f"Unknown resource: {uri}")
        try:
            text = resource.handler()
        except Exception as exc:
            return self._error(msg_id, METHOD_NOT_FOUND, f"Cannot read {uri}: {exc}")
        return self._result(msg_id, {"contents": [{"uri": uri, "mimeType": resource.mime_type, "text": text}]})

    def serve_stdio(self, stdin: TextIO | None = None, stdout: TextIO | None = None) -> None:
        """Blocking loop: one JSON line in, zero or one JSON line out. Nothing else on stdout."""
        stdin = stdin or sys.stdin
        stdout = stdout or sys.stdout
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
