from __future__ import annotations

import io
import json
from pathlib import Path

import httpx
import pytest

from aiorch.mcp.tools import build_server
from aiorch.state.store import init_context, load_state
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
        "compress_log",
        "get_status",
        "run_tier0",
        "cache_lookup",
        "cache_store",
        "open_dashboard",
        "app_refresh_status",
        "app_set_preset",
        "app_clear_cooldown",
        "app_set_cooldown",
        "app_prepare_resume",
        "app_probe_models",
        "app_set_models",
        "get_repo_map",
        "sync_ide",
        "doctor",
        "get_usage",
        "get_context_budget",
        "get_history",
    }
    assert all("annotations" in t for t in tools)
    assert "prompts" in resp["result"]["capabilities"]
    assert server.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert server.handle_message({"jsonrpc": "2.0", "method": "custom/notify"}) is None  # no id -> notification
    assert server.handle_message(_rpc("ping"))["result"] == {}

    prompts = server.handle_message(_rpc("prompts/list"))["result"]["prompts"]
    assert [p["name"] for p in prompts] == ["handoff_brief"]
    prompt_res = server.handle_message(_rpc("prompts/get", params={"name": "handoff_brief"}))
    assert "ai-wrap init" in prompt_res["result"]["messages"][0]["content"]["text"]

    resources = server.handle_message(_rpc("resources/list"))["result"]["resources"]
    assert {r["uri"] for r in resources} == {
        "ai-context://handoff",
        "ai-context://architecture",
        "ai-context://decisions",
        "ai-context://session-state",
        "ui://ai-wrap/status.html",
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
    from tests.conftest import mock_ollama_client, write_large_change

    init_context(git_repo)
    write_large_change(git_repo)
    run_git(git_repo, "add", ".")
    monkeypatch.setattr("aiorch.compress.diff_compressor.make_client", lambda: mock_ollama_client())

    out = _call(build_server(git_repo), "compress_diff", {"staged": True})
    assert out["result"]["isError"] is False
    text = out["result"]["content"][0]["text"]
    assert "Add Phase 2 compression" in text and "Changed files (" in text  # overlay + deterministic skeleton


def test_compress_diff_tool_deterministic_and_offline_never_error(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aiorch.compress.ollama_client import OllamaOfflineError
    from aiorch.state.store import init_context
    from tests.conftest import write_large_change

    init_context(git_repo)
    write_large_change(git_repo)
    run_git(git_repo, "add", ".")

    def never() -> object:
        raise AssertionError("deterministic=True must not create an Ollama client")

    monkeypatch.setattr("aiorch.compress.diff_compressor.make_client", never)
    det = _call(build_server(git_repo), "compress_diff", {"staged": True, "deterministic": True})
    assert det["result"]["isError"] is False
    assert "Changed files (" in det["result"]["content"][0]["text"]

    def offline() -> object:
        raise OllamaOfflineError("Ollama is not running")

    monkeypatch.setattr("aiorch.compress.diff_compressor.make_client", offline)
    off = _call(build_server(git_repo), "compress_diff", {"staged": True})
    assert off["result"]["isError"] is False
    assert "local LLM unavailable" in off["result"]["content"][0]["text"]


def test_run_tier0_tool_returns_capture_path_for_failures(git_repo: Path) -> None:
    import sys

    from aiorch.state.store import init_context

    init_context(git_repo)
    exe = sys.executable.replace("\\", "\\\\")
    (git_repo / ".ai-context" / "config.toml").write_text(
        'stack = "python"\n\n[checks]\n'
        f'fail_check = ["{exe}", "-c", "import sys; print(\'boom ValueError\'); sys.exit(3)"]\n'
        f'ok_check = ["{exe}", "-c", "print(1)"]\n',
        encoding="utf-8",
    )
    server = build_server(git_repo)
    failing = json.loads(_call(server, "run_tier0", {"check": "fail_check"})["result"]["content"][0]["text"])
    assert failing["ok"] is False and failing["capture_path"].startswith(".ai-context/local/logs/captures/")
    assert (git_repo / failing["capture_path"]).is_file()
    passing = json.loads(_call(server, "run_tier0", {"check": "ok_check"})["result"]["content"][0]["text"])
    assert passing["ok"] is True and "capture_path" not in passing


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


def test_mcp_hardening_compress_log_decisions_and_errors(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from aiorch.state.store import init_context
    from tests.conftest import VALID_LOG_JSON, make_large_failing_log, mock_ollama_client

    init_context(git_repo)
    server = build_server(git_repo)

    # Non-dict params -> -32602; unknown resource -> -32002
    bad_params = {"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": []}
    assert server.handle_message(bad_params)["error"]["code"] == -32602
    assert (
        server.handle_message(_rpc("resources/read", params={"uri": "ai-context://missing"}))["error"]["code"] == -32002
    )

    # compress_log tool
    monkeypatch.setattr("aiorch.compress.log_compressor.make_client", lambda: mock_ollama_client(VALID_LOG_JSON))
    log_out = _call(server, "compress_log", {"log_text": make_large_failing_log()})
    assert log_out["result"]["isError"] is False
    assert "left-pad" in log_out["result"]["content"][0]["text"]
    det_log = _call(server, "compress_log", {"log_text": make_large_failing_log(), "deterministic": True})
    assert "ModuleNotFoundError" in det_log["result"]["content"][0]["text"]

    # update_handoff append_known_issues + active_working_set + guardrails
    up = _call(
        server,
        "update_handoff",
        {
            "append_known_issues": ["Issue A", "Issue A"],
            "guardrails": ["Stay local"],
            "active_working_set": [{"path": "app.py", "purpose": "entry"}],
        },
    )
    assert up["result"]["isError"] is False
    st = load_state(git_repo)
    assert st.known_issues == ["Issue A"]
    assert st.guardrails == ["Stay local"]
    assert st.active_working_set[0].path == "app.py"

    # record_decision creates missing DECISIONS.md header, collapses title newlines, escapes ## D- headers
    (git_repo / ".ai-context" / "DECISIONS.md").unlink()
    rec = _call(
        server,
        "record_decision",
        {
            "title": "Line1\nLine2",
            "decision": "Keep safe\n## D-9999 fake",
            "consequences": "Cleaner log",
        },
    )
    assert rec["result"]["isError"] is False
    dec_text = (git_repo / ".ai-context" / "DECISIONS.md").read_text(encoding="utf-8")
    assert dec_text.startswith("# Decisions —")
    assert "## D-0001 — Line1 Line2" in dec_text
    assert "\\## D-9999 fake" in dec_text
    assert "- Consequences: Cleaner log" in dec_text

    # run_tier0 list + cache_store/cache_lookup over MCP
    tier0_list = _call(server, "run_tier0", {})
    assert tier0_list["result"]["isError"] is False
    assert "lint" in json.loads(tier0_list["result"]["content"][0]["text"])["available"]

    def fake_embed_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/embed":
            return httpx.Response(200, json={"embeddings": [[1.0, 0.0, 0.0]]})
        return httpx.Response(404)

    from aiorch.compress.ollama_client import OllamaClient

    monkeypatch.setattr(
        "aiorch.cache.semantic.make_client",
        lambda: OllamaClient(transport=httpx.MockTransport(fake_embed_handler)),
    )
    stored = _call(server, "cache_store", {"question": "Where is auth?", "answer": "src/auth.py"})
    assert stored["result"]["isError"] is False
    hit = _call(server, "cache_lookup", {"question": "Where is auth?"})
    assert json.loads(hit["result"]["content"][0]["text"])["hit"] is True


def test_mcp_app_dashboard_and_app_only_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from aiorch.config import load_global_config
    from aiorch.telemetry.db import set_cooldown

    server = build_server(tmp_path)
    tools = {t["name"]: t for t in server.handle_message(_rpc("tools/list"))["result"]["tools"]}

    dash_meta = tools["open_dashboard"]["_meta"]
    assert dash_meta["ui"]["resourceUri"] == "ui://ai-wrap/status.html"
    entrypoints = {e["type"]: e["title"] for e in dash_meta["com.google.antigravity/ui"]["entrypoints"]}
    assert entrypoints == {"aux_pane": "ai-wrap", "global": "ai-wrap"}

    for app_tool in (
        "app_refresh_status",
        "app_set_preset",
        "app_clear_cooldown",
        "app_probe_models",
        "app_set_models",
    ):
        assert tools[app_tool]["_meta"]["ui"]["visibility"] == ["app"]

    res = server.handle_message(_rpc("resources/read", params={"uri": "ui://ai-wrap/status.html"}))
    content = res["result"]["contents"][0]
    assert content["mimeType"] == "text/html;profile=mcp-app"
    assert content["_meta"] == {"ui": {"prefersBorder": False}}
    html = content["text"]
    assert html.startswith("<!doctype html>")
    assert 1000 < len(html.encode("utf-8")) < 10 * 1024 * 1024
    assert "app_set_preset" in html
    assert "<datalist" not in html and "<select" not in html
    assert '<script src="http' not in html and '<link rel="stylesheet" href="http' not in html
    for marker in (
        "warm_context",
        "shell_guard",
        "compression_by_kind",
        "warning_details",
        "context-budget-details",
        ".hidden { display: none !important; }",
        '<details id="preset-details" class="preset-details">',
        "not_applicable",
    ):
        assert marker in html, marker
    assert '<details id="preset-details" class="preset-details" open>' not in html
    assert ".message.includes(" in html
    app_ts = (Path(__file__).resolve().parents[1] / "ui" / "mcp-app" / "src" / "app.ts").read_text(encoding="utf-8")
    assert "!d.message.includes(d.target)" in app_ts

    custom_html = tmp_path / "custom.html"
    custom_html.write_text("<html><body>dev-override</body></html>", encoding="utf-8")
    monkeypatch.setenv("AI_WRAP_APP_HTML", str(custom_html))
    overridden = server.handle_message(_rpc("resources/read", params={"uri": "ui://ai-wrap/status.html"}))
    assert "dev-override" in overridden["result"]["contents"][0]["text"]
    monkeypatch.delenv("AI_WRAP_APP_HTML", raising=False)

    dash = _call(server, "open_dashboard", {})
    assert dash["result"]["isError"] is False
    assert dash["result"]["structuredContent"]["preset"] == "balanced"
    assert "preset=balanced" in dash["result"]["content"][0]["text"]
    assert "kept_local=" in dash["result"]["content"][0]["text"]
    assert "cloud=not_tracked" in dash["result"]["content"][0]["text"]

    refreshed = _call(server, "app_refresh_status", {})
    assert refreshed["result"]["structuredContent"]["preset"] == "balanced"

    preset_res = _call(server, "app_set_preset", {"preset": "quota_saver"})
    assert preset_res["result"]["isError"] is False
    assert preset_res["result"]["structuredContent"]["preset"] == "quota_saver"
    assert load_global_config().routing.preset == "quota_saver"

    bad_preset = _call(server, "app_set_preset", {"preset": "nope"})
    assert bad_preset["result"]["isError"] is True

    set_cooldown(tmp_path, "claude", 120.0, "429")
    cleared = _call(server, "app_clear_cooldown", {"provider": "claude"})
    assert cleared["result"]["isError"] is False
    assert "Cleared cooldown for claude" in cleared["result"]["content"][0]["text"]
    assert cleared["result"]["structuredContent"]["providers"].get("claude") is None


# doctor probes the GPU; on Windows without nvidia-smi it starts PowerShell, which writes under %APPDATA%.
@pytest.mark.usefixtures("user_home")
def test_mcp_repo_map_and_sync_ide_tools(git_repo: Path) -> None:
    from aiorch.state.store import init_context

    init_context(git_repo)
    (git_repo / "app.py").write_text("def hello(name: str) -> str:\n    return name\n", encoding="utf-8")
    run_git(git_repo, "add", "app.py")
    server = build_server(git_repo)

    mapped = _call(server, "get_repo_map", {"budget_tokens": 500})
    assert mapped["result"]["isError"] is False
    assert "def hello(name: str) -> str" in mapped["result"]["content"][0]["text"]

    synced = _call(server, "sync_ide", {"targets": ["claude"], "git_exclude": True})
    assert synced["result"]["isError"] is False
    assert (git_repo / ".claude" / "CLAUDE.local.md").is_file()

    cleaned = _call(server, "sync_ide", {"targets": ["claude"], "clean": True})
    assert cleaned["result"]["isError"] is False
    assert not (git_repo / ".claude" / "CLAUDE.local.md").exists()

    doc = _call(server, "doctor", {"no_ollama": True})
    assert doc["result"]["isError"] is False
    doc_payload = json.loads(doc["result"]["content"][0]["text"])
    assert doc_payload["healthy"] is True
    assert doc_payload["machine"]["recommended_profile"] in {"cpu", "6gb", "12gb", "24gb"}


def test_mcp_usage_context_and_history_tools(git_repo: Path) -> None:
    from aiorch.state.store import init_context
    from aiorch.telemetry.usage import log_manual_usage

    init_context(git_repo)
    log_manual_usage("claude_pro", tokens=1200, cost_usd=0.05, project=git_repo.name)
    server = build_server(git_repo)

    usage_raw = _call(server, "get_usage", {"group_by": "project", "since": "24h"})["result"]["content"][0]["text"]
    usage_res = json.loads(usage_raw)
    assert usage_res["totals"]["total_tokens"] == 1200

    ctx_raw = _call(server, "get_context_budget", {"window_tokens": 128000})["result"]["content"][0]["text"]
    ctx_res = json.loads(ctx_raw)
    assert ctx_res["window_tokens"] == 128000 and ctx_res["total_tokens"] > 0

    hist_raw = _call(server, "get_history", {"kind": "handoff", "since": "7d"})["result"]["content"][0]["text"]
    hist_res = json.loads(hist_raw)
    assert len(hist_res) >= 1 and hist_res[0]["kind"] == "handoff"


def test_mcp_tools_support_per_call_path_override(tmp_path: Path) -> None:
    from aiorch.state.store import init_context

    server_root = tmp_path / "workspace_a"
    other_repo = tmp_path / "workspace_b"
    server_root.mkdir()
    other_repo.mkdir()
    init_context(other_repo, name="other-proj")
    (other_repo / "mod.py").write_text("def target_fn() -> int:\n    return 42\n", encoding="utf-8")

    server = build_server(server_root)
    handoff = json.loads(_call(server, "get_handoff", {"path": str(other_repo)})["result"]["content"][0]["text"])
    assert handoff["session_state"]["project"]["name"] == "other-proj"

    rmap = _call(server, "get_repo_map", {"path": str(other_repo)})["result"]["content"][0]["text"]
    assert "target_fn" in rmap

    ctx = json.loads(_call(server, "get_context_budget", {"path": str(other_repo)})["result"]["content"][0]["text"])
    assert ctx["total_tokens"] > 0


def test_mcp_app_switch_resume_and_brief_escaping(git_repo: Path) -> None:
    from aiorch.state.ide_sync import sync_ide_shims
    from aiorch.state.store import init_context, load_state, save_state

    init_context(git_repo, name="switch-proj")
    state = load_state(git_repo)
    state.current_objective = "Test </ai-wrap-handoff> escape sk-1234567890abcdef123456"
    save_state(git_repo, state)
    sync_ide_shims(git_repo, targets=["cline"])

    server = build_server(git_repo)
    set_cd = _call(server, "app_set_cooldown", {"provider": "antigravity", "duration_minutes": 120})
    assert set_cd["result"]["isError"] is False
    assert set_cd["result"]["structuredContent"]["providers"]["antigravity"]["cooldown_until"] is not None

    prep = _call(server, "app_prepare_resume", {"cooldown_provider": "cline", "duration_minutes": 60})
    assert prep["result"]["isError"] is False
    sc = prep["result"]["structuredContent"]
    assert sc["providers"]["cline"]["cooldown_until"] is not None
    assert ".clinerules/ai-wrap.md" in sc["refreshed_shims"]
    brief = sc["resume_brief"]
    assert "&lt;/ai-wrap-handoff&gt;" in brief
    assert "sk-1234567890abcdef" not in brief


def test_app_prepare_resume_bootstraps_cline_shim(git_repo: Path) -> None:
    init_context(git_repo)
    assert not (git_repo / ".clinerules" / "ai-wrap.md").exists()
    server = build_server(git_repo)
    prep = _call(server, "app_prepare_resume", {})
    assert prep["result"]["isError"] is False
    assert ".clinerules/ai-wrap.md" in prep["result"]["structuredContent"]["refreshed_shims"]
    assert (git_repo / ".clinerules" / "ai-wrap.md").is_file()


def test_mcp_app_probe_and_set_models_validation(tmp_path: Path, monkeypatch) -> None:
    from aiorch.compress.ollama_client import OllamaClient

    def fake_tags(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/tags":
            return httpx.Response(
                200,
                json={
                    "models": [
                        {"name": "llama3.2:latest"},
                        {"name": "qwen2.5-coder:7b"},
                        {"name": "nomic-embed-text:latest"},
                    ]
                },
            )
        if req.url.path == "/api/ps":
            return httpx.Response(200, json={"models": []})
        raise AssertionError(req.url.path)

    monkeypatch.setattr(
        "aiorch.system.models._make_probe_client",
        lambda _cfg: OllamaClient(transport=httpx.MockTransport(fake_tags)),
    )
    server = build_server(tmp_path)

    probed = _call(server, "app_probe_models", {})
    assert probed["result"]["isError"] is False
    inv = probed["result"]["structuredContent"]["models_inventory"]
    assert inv["reachable"] is True and "qwen2.5-coder:7b" in inv["chat_models"]
    assert "Backend=ollama" in probed["result"]["content"][0]["text"]
    assert inv["capabilities"]["backend"] == "ollama"

    # Reject forbidden/unknown keys (including runtime/URL/key fields), heavy, non-string values, and uninstalled tags
    for bad_args in (
        {"backend": "openai_compat", "coder": "qwen2.5-coder:7b"},
        {"base_url": "http://127.0.0.1:8080", "coder": "qwen2.5-coder:7b"},
        {"embed_backend": "disabled", "coder": "qwen2.5-coder:7b"},
        {"embed_base_url": "http://127.0.0.1:8081", "coder": "qwen2.5-coder:7b"},
        {"api_key_env": "MY_KEY", "coder": "qwen2.5-coder:7b"},
        {"ollama_base_url": "http://169.254.169.254", "coder": "qwen2.5-coder:7b"},
        {"heavy": "qwen2.5-coder:7b"},
        {"verify_installed": False, "coder": "qwen2.5-coder:7b"},
        {"coder": 123},
        {"coder": "missing:latest"},
    ):
        bad = _call(server, "app_set_models", bad_args)
        assert bad["result"]["isError"] is True

    ok = _call(server, "app_set_models", {"coder": "qwen2.5-coder:7b"})
    assert ok["result"]["isError"] is False
    assert ok["result"]["structuredContent"]["models"]["coder"] == "qwen2.5-coder:7b"
    assert ok["result"]["structuredContent"]["model_switch"]["verified_installed"] is True


def test_mcp_cache_lookup_includes_match_type_and_model(tmp_path: Path, monkeypatch) -> None:
    from aiorch.cache.semantic import CacheMatch

    monkeypatch.setattr(
        "aiorch.mcp.tools.lookup_qa",
        lambda *_args, **_kwargs: CacheMatch(
            id=1,
            question="Q",
            answer="A",
            score=1.0,
            head_sha="",
            hits=2,
            match_type="exact",
            model="nomic-embed-text:latest",
        ),
    )
    server = build_server(tmp_path)
    res = _call(server, "cache_lookup", {"question": "Q"})
    assert res["result"]["isError"] is False
    payload = json.loads(res["result"]["content"][0]["text"])
    assert payload["match_type"] == "exact" and payload["model"] == "nomic-embed-text:latest"


def test_mcp_cache_store_related_files_and_lookup_soft_stale(git_repo: Path) -> None:
    from aiorch.config import save_local_runtime

    save_local_runtime(embed_backend="disabled")
    init_context(git_repo, name="mcp-cache")
    (git_repo / "other.py").write_text("x = 1\n", encoding="utf-8")
    run_git(git_repo, "add", ".")
    run_git(git_repo, "commit", "-m", "baseline")

    server = build_server(git_repo)
    stored = _call(
        server,
        "cache_store",
        {"question": "What does app.py print?", "answer": "hello", "related_files": ["app.py"]},
    )
    assert stored["result"]["isError"] is False
    assert json.loads(stored["result"]["content"][0]["text"])["related_files"] == ["app.py"]

    (git_repo / "other.py").write_text("x = 2\n", encoding="utf-8")
    run_git(git_repo, "add", "other.py")
    run_git(git_repo, "commit", "-m", "unrelated change")

    fresh = json.loads(
        _call(server, "cache_lookup", {"question": "What does app.py print?"})["result"]["content"][0]["text"]
    )
    assert fresh["hit"] is True and fresh["stale"] is False and fresh["related_files"] == ["app.py"]

    (git_repo / "app.py").write_text("print('v2')\n", encoding="utf-8")
    stale = json.loads(
        _call(server, "cache_lookup", {"question": "What does app.py print?"})["result"]["content"][0]["text"]
    )
    assert stale["hit"] is True
    assert stale["stale"] is True
    assert stale["stale_reason"] == "related_files_changed"
    assert stale["changed_files"] == ["app.py"]
    assert "app.py" in stale["stale_hint"]

    miss = json.loads(
        _call(server, "cache_lookup", {"question": "What does app.py print?", "include_stale": False})["result"][
            "content"
        ][0]["text"]
    )
    assert miss["hit"] is False
