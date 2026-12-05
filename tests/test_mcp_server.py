from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from aiorch.mcp.tools import build_server
from aiorch.state.store import load_state
from tests.conftest import run_git


def _rpc(method: str, msg_id: int = 1, params: dict | None = None) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params or {}}


def _call(server, name: str, arguments: dict | None = None) -> dict:
    return server.handle_message(_rpc("tools/call", params={"name": name, "arguments": arguments or {}}))


def test_initialize_tools_list_and_notifications(tmp_path: Path) -> None:
    server = build_server(tmp_path)
    resp = server.handle_message(_rpc("initialize", params={"protocolVersion": "2024-11-05", "capabilities": {}}))
    assert resp["result"]["serverInfo"]["name"] == "ai-wrap"
    assert resp["result"]["protocolVersion"] == "2024-11-05"  # client version echoed
    assert "tools" in resp["result"]["capabilities"]
    assert "resources" in resp["result"]["capabilities"]

    tools = server.handle_message(_rpc("tools/list"))["result"]["tools"]
    assert {t["name"] for t in tools} == {
        "get_handoff",
        "get_architecture",
        "get_decisions",
        "update_handoff",
        "record_decision",
        "compress_diff",
        "get_status",
    }
    assert server.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert server.handle_message(_rpc("ping"))["result"] == {}

    resources = server.handle_message(_rpc("resources/list"))["result"]["resources"]
    assert {r["uri"] for r in resources} == {
        "ai-context://handoff",
        "ai-context://architecture",
        "ai-context://decisions",
        "ai-context://session-state",
    }


def test_handoff_tools_and_resources(tmp_path: Path) -> None:
    from aiorch.state.store import init_context

    init_context(tmp_path)
    server = build_server(tmp_path)

    report = json.loads(_call(server, "get_handoff")["result"]["content"][0]["text"])
    assert "session_state" in report and report["staleness"]["fresh"] is True

    out = _call(server, "update_handoff", {"objective": "From MCP", "next_action": "Next MCP step"})
    assert out["result"]["isError"] is False
    state = load_state(tmp_path)
    assert state.current_objective == "From MCP"
    assert state.next_action == "Next MCP step"

    out = _call(server, "record_decision", {"title": "Use MCP", "decision": "Adopt stdio", "rationale": "Zero deps"})
    assert json.loads(out["result"]["content"][0]["text"])["recorded"] == "D-0002"
    text = (tmp_path / ".ai-context" / "DECISIONS.md").read_text(encoding="utf-8")
    assert "## D-0002 — Use MCP" in text and "Zero deps" in text

    resource = server.handle_message(_rpc("resources/read", params={"uri": "ai-context://decisions"}))
    assert "D-0002" in resource["result"]["contents"][0]["text"]

    bad = _call(server, "update_handoff", {})
    assert bad["result"]["isError"] is True


def test_compress_diff_tool_uses_local_pipeline(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from aiorch.state.store import init_context
    from tests.conftest import mock_ollama_client

    init_context(git_repo)
    (git_repo / "app.py").write_text("print('mcp change')\n", encoding="utf-8")
    run_git(git_repo, "add", ".")
    monkeypatch.setattr("aiorch.compress.diff_compressor.make_client", lambda: mock_ollama_client())

    out = _call(build_server(git_repo), "compress_diff", {"staged": True})
    assert out["result"]["isError"] is False
    assert "Add Phase 2 compression" in out["result"]["content"][0]["text"]


def test_get_status_tool_shape(tmp_path: Path) -> None:
    server = build_server(tmp_path)
    status = json.loads(_call(server, "get_status")["result"]["content"][0]["text"])
    assert status["preset"] == "balanced"
    assert "roi" in status and "providers" in status and "recent" in status


def test_stdout_carries_only_jsonrpc_frames(tmp_path: Path) -> None:
    """Every stdout line must parse as JSON-RPC; no logs/banners may leak."""
    server = build_server(tmp_path)
    lines = [
        json.dumps(_rpc("initialize")),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        json.dumps(_rpc("tools/list", msg_id=2)),
        json.dumps(_rpc("tools/call", msg_id=3, params={"name": "get_status", "arguments": {}})),
        "this is not json",
        json.dumps(_rpc("no/such/method", msg_id=4)),
    ]
    stdin = io.StringIO("\n".join(lines) + "\n")
    stdout = io.StringIO()
    server.serve_stdio(stdin=stdin, stdout=stdout)

    emitted = [line for line in stdout.getvalue().splitlines() if line.strip()]
    assert len(emitted) == 5  # initialize, tools/list, tools/call, parse error, unknown method
    parsed = [json.loads(line) for line in emitted]  # raises if any stray bytes exist
    assert all(msg["jsonrpc"] == "2.0" for msg in parsed)
    codes = {msg["error"]["code"] for msg in parsed if "error" in msg}
    assert codes == {-32700, -32601}
    assert all(msg.get("id") is None for msg in parsed if "error" in msg and msg["error"]["code"] == -32700)
