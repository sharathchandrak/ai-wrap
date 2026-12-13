from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from aiorch.config import (
    GlobalConfig,
    LocalRuntimeConfig,
    ProviderConfig,
    save_local_runtime,
    save_profile_selection,
    write_global_config,
)
from aiorch.proxy.adapters.factory import build_adapters
from aiorch.proxy.app import create_app
from aiorch.state.store import init_context, load_state, save_state
from aiorch.telemetry.db import db_path, get_cooldown, get_runtime_state, global_db_path, record_request

OPENAI_OK = {
    "id": "chat-1",
    "object": "chat.completion",
    "choices": [{"index": 0, "message": {"role": "assistant", "content": "gemini ok"}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
}
ANTHROPIC_OK = {
    "id": "msg_1",
    "model": "claude-test",
    "content": [{"type": "text", "text": "claude ok"}],
    "stop_reason": "end_turn",
    "usage": {"input_tokens": 10, "output_tokens": 4},
}
SSE_OK = (
    'data: {"id":"c1","object":"chat.completion.chunk","created":1,"model":"m",'
    '"choices":[{"index":0,"delta":{"role":"assistant","content":"Hel"},"finish_reason":null}]}\n\n'
    'data: {"id":"c1","object":"chat.completion.chunk","created":1,"model":"m",'
    '"choices":[{"index":0,"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":3,"completion_tokens":2,"total_tokens":5}}\n\n'
    "data: [DONE]\n\n"
)


def _cfg(**routing) -> GlobalConfig:
    return GlobalConfig(
        routing={"preset": "max_quality", **routing},
        providers={
            "claude": ProviderConfig(adapter="anthropic", model="claude-test", priority=10),
            "gemini": ProviderConfig(adapter="gemini", model="gemini-test", priority=20),
        },
    )


def _client(root: Path, handlers: dict, cfg: GlobalConfig) -> tuple[TestClient, dict]:
    calls: dict[str, list] = {name: [] for name in handlers}

    def wrap(name, fn):
        def handler(request: httpx.Request) -> httpx.Response:
            calls[name].append(request)
            return fn(request)

        return handler

    transports = {name: httpx.MockTransport(wrap(name, fn)) for name, fn in handlers.items()}
    adapters = build_adapters(cfg, transports=transports)
    return TestClient(create_app(root, adapters=adapters, global_cfg=cfg), base_url="http://127.0.0.1:8787"), calls


def _ok_json(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json=OPENAI_OK)


def test_health_and_models(tmp_path: Path) -> None:
    client, _ = _client(tmp_path, {"local": _ok_json, "claude": _ok_json, "gemini": _ok_json}, _cfg())
    health = client.get("/health").json()
    assert health["status"] == "ok"
    assert set(health["providers"]) == {"local", "claude", "gemini"}
    models = client.get("/v1/models").json()["data"]
    ids = {m["id"] for m in models}
    assert {"local", "claude", "gemini", "claude-test", "gemini-test"} <= ids


def test_malformed_json_returns_clean_400(tmp_path: Path) -> None:
    client, _ = _client(tmp_path, {"local": _ok_json}, _cfg())
    resp = client.post("/v1/chat/completions", content="{model: not-json", headers={"content-type": "application/json"})
    assert resp.status_code == 400
    assert resp.json()["error"]["type"] == "invalid_json"


def test_reactive_429_failover_to_next_provider(tmp_path: Path) -> None:
    def claude_down(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": "rate limited"}, headers={"retry-after": "7"})

    client, calls = _client(tmp_path, {"claude": claude_down, "gemini": _ok_json}, _cfg())
    resp = client.post(
        "/v1/chat/completions",
        json={"model": "generic", "messages": [{"role": "user", "content": "design a system"}]},
    )
    assert resp.status_code == 200
    assert resp.headers["x-ai-wrap-provider"] == "gemini"
    assert resp.json()["choices"][0]["message"]["content"] == "gemini ok"
    assert len(calls["claude"]) == 1 and len(calls["gemini"]) == 1
    assert get_cooldown(tmp_path, "claude") is not None

    with sqlite3.connect(db_path(tmp_path)) as conn:
        rows = conn.execute("SELECT provider, status, failover_from FROM request_log ORDER BY id").fetchall()
    assert ("claude", 429, None) in rows
    assert ("gemini", 200, "claude") in rows


def test_proactive_85_percent_cap_reroutes_without_calling(tmp_path: Path) -> None:
    cfg = _cfg()
    cfg.providers["claude"].hourly_request_cap = 1  # already exhausted -> >=85%
    record_request(tmp_path, provider="claude", status=200)

    def claude_should_not_run(request: httpx.Request) -> httpx.Response:
        raise AssertionError("claude must be skipped proactively")

    client, calls = _client(tmp_path, {"claude": claude_should_not_run, "gemini": _ok_json}, cfg)
    resp = client.post(
        "/v1/chat/completions",
        json={"model": "generic", "messages": [{"role": "user", "content": "design a system"}]},
    )
    assert resp.status_code == 200
    assert resp.headers["x-ai-wrap-provider"] == "gemini"
    assert calls["claude"] == []


def _ok_with(text: str):
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(json.dumps(OPENAI_OK))
        body["choices"][0]["message"]["content"] = text
        return httpx.Response(200, json=body)

    return handler


def test_tag_is_stripped_and_forces_provider(tmp_path: Path) -> None:
    client, calls = _client(tmp_path, {"gemini": _ok_json, "local": _ok_with("local ok")}, _cfg())
    resp = client.post(
        "/v1/chat/completions",
        json={"model": "generic", "messages": [{"role": "user", "content": "@gemini say hi UNIQUEPAYLOAD"}]},
    )
    assert resp.status_code == 200
    assert resp.headers["x-ai-wrap-provider"] == "gemini"
    upstream = json.loads(calls["gemini"][0].content)
    assert upstream["messages"][0]["content"] == "say hi UNIQUEPAYLOAD"  # tag removed
    assert upstream["model"] == "gemini-test"

    # Privacy: neither the prompt payload nor keys may appear in telemetry.
    with sqlite3.connect(db_path(tmp_path)) as conn:
        dump = " ".join(str(r) for r in conn.execute("SELECT * FROM request_log").fetchall())
    assert "UNIQUEPAYLOAD" not in dump
    assert "secret" not in dump


def test_streaming_sse_passthrough_and_metering(tmp_path: Path) -> None:
    def sse_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=SSE_OK.encode(), headers={"content-type": "text/event-stream"})

    client, _ = _client(tmp_path, {"local": sse_handler}, _cfg())
    with client.stream(
        "POST",
        "/v1/chat/completions",
        json={"model": "local", "stream": True, "messages": [{"role": "user", "content": "hi"}]},
    ) as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        body = "".join(resp.iter_text())
    assert "Hel" in body
    assert body.rstrip().endswith("data: [DONE]")
    with sqlite3.connect(db_path(tmp_path)) as conn:
        row = conn.execute(
            "SELECT provider, prompt_tokens, completion_tokens FROM request_log ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert row == ("local", 3, 2)  # usage recovered from the stream's final chunk


def test_handoff_injection_on_switch_and_no_duplicate(tmp_path: Path) -> None:
    init_context(tmp_path)
    state = load_state(tmp_path)
    state.ai_brief = "BRIEF-CONTENT-123"
    save_state(tmp_path, state)

    def claude_ok(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=ANTHROPIC_OK)

    client, calls = _client(tmp_path, {"claude": claude_ok}, _cfg())
    payload = {"model": "generic", "messages": [{"role": "user", "content": "continue the work"}]}

    resp1 = client.post("/v1/chat/completions", json=payload)
    assert resp1.status_code == 200
    assert resp1.json()["choices"][0]["message"]["content"] == "claude ok"  # translated upstream
    body1 = json.loads(calls["claude"][0].content)
    assert "<ai-wrap-handoff" in body1.get("system", "")
    assert "BRIEF-CONTENT-123" in body1["system"]
    assert get_runtime_state(tmp_path, "active_provider") == "claude"
    assert load_state(tmp_path).active_provider == "local"  # SESSION_STATE.json stays clean

    resp2 = client.post("/v1/chat/completions", json=payload)
    assert resp2.status_code == 200
    body2 = json.loads(calls["claude"][1].content)
    assert "system" not in body2  # same provider now: no duplicate injection


def test_loopback_host_origin_and_bad_payload_guards(tmp_path: Path) -> None:
    client, _ = _client(tmp_path, {"local": _ok_json}, _cfg())
    assert client.get("/health", headers={"host": "evil.example"}).status_code == 403
    assert client.get("/health", headers={"host": "testserver"}).status_code == 403
    assert (
        client.post("/api/preset", json={"preset": "balanced"}, headers={"origin": "https://evil.example"}).status_code
        == 403
    )
    assert client.post("/api/preset", content="{bad", headers={"content-type": "application/json"}).status_code == 400
    assert client.post("/v1/chat/completions", json=[1, 2]).status_code == 400


def test_model_id_pinning_missing_key_skip_and_transport_failover(tmp_path: Path, capsys) -> None:
    # Missing API keys without mock transport/base_url skip cloud adapters cleanly.
    adapters = build_adapters(_cfg())
    assert set(adapters) == {"local"}
    assert "skipping provider" in capsys.readouterr().err

    def broken_claude(request: httpx.Request) -> httpx.Response:
        raise httpx.RemoteProtocolError("connection reset", request=request)

    client, calls = _client(tmp_path, {"claude": broken_claude, "gemini": _ok_json}, _cfg())
    resp = client.post(
        "/v1/chat/completions",
        json={"model": "gemini-test", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert resp.status_code == 200
    assert resp.headers["x-ai-wrap-provider"] == "gemini"
    assert resp.headers["x-ai-wrap-route"] == "model-alias"
    assert calls["claude"] == []

    # Without model pin, broken_claude triggers RemoteProtocolError failover to gemini.
    resp2 = client.post(
        "/v1/chat/completions",
        json={"model": "generic", "messages": [{"role": "user", "content": "design an API"}]},
    )
    assert resp2.status_code == 200
    assert resp2.headers["x-ai-wrap-provider"] == "gemini"


def test_aborted_stream_not_logged_200_and_http_date_retry_after(tmp_path: Path) -> None:
    from aiorch.proxy.engine import parse_retry_after

    assert parse_retry_after("Wed, 21 Oct 2015 07:28:00 GMT") == 1.0  # past HTTP-date clamps to >=1s

    def err_sse(request: httpx.Request) -> httpx.Response:
        content = b'data: {"error":{"message":"midstream fail"}}\n\ndata: [DONE]\n\n'
        return httpx.Response(200, content=content, headers={"content-type": "text/event-stream"})

    client, _ = _client(tmp_path, {"local": err_sse}, _cfg())
    with client.stream(
        "POST",
        "/v1/chat/completions",
        json={"model": "local", "stream": True, "messages": [{"role": "user", "content": "hi"}]},
    ) as resp:
        assert resp.status_code == 200
        _ = "".join(resp.iter_text())

    with sqlite3.connect(db_path(tmp_path)) as conn:
        row = conn.execute("SELECT status, error FROM request_log ORDER BY id DESC LIMIT 1").fetchone()
    assert row[0] == 502 and "midstream fail" in row[1]
    assert not global_db_path().exists()


def test_anthropic_messages_ingress_and_count_tokens(tmp_path: Path) -> None:
    def claude_fail_429(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"retry-after": "60"}, text="rate limit")

    client, calls = _client(tmp_path, {"claude": claude_fail_429, "gemini": _ok_json}, _cfg())

    # count_tokens returns input_tokens estimate without calling upstream
    cnt = client.post("/v1/messages/count_tokens", json={"messages": [{"role": "user", "content": "hello world"}]})
    assert cnt.status_code == 200 and cnt.json()["input_tokens"] > 0
    assert calls["claude"] == [] and calls["gemini"] == []

    # Invalid payload -> Anthropic error shape
    assert client.post("/v1/messages", json={"model": "x"}).status_code == 400

    # Non-streaming /v1/messages fails over from 429 claude -> gemini and returns Anthropic Message shape
    resp = client.post(
        "/v1/messages",
        json={
            "model": "claude-sonnet-4-5",
            "max_tokens": 256,
            "messages": [{"role": "user", "content": [{"type": "text", "text": "design a cache"}]}],
        },
    )
    assert resp.status_code == 200
    assert resp.headers["x-ai-wrap-provider"] == "gemini"
    data = resp.json()
    assert data["type"] == "message" and data["role"] == "assistant"
    assert data["content"][0] == {"type": "text", "text": "gemini ok"}

    # Streaming /v1/messages against @local emits valid Anthropic SSE events
    def sse_local(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=SSE_OK.encode(), headers={"content-type": "text/event-stream"})

    sclient, _ = _client(tmp_path, {"local": sse_local}, _cfg())
    with sclient.stream(
        "POST",
        "/v1/messages",
        json={"model": "local", "max_tokens": 128, "stream": True, "messages": [{"role": "user", "content": "hi"}]},
    ) as sresp:
        assert sresp.status_code == 200
        body = "".join(sresp.iter_text())
    assert "event: message_start" in body
    assert "event: content_block_delta" in body
    assert "Hel" in body
    assert "event: message_stop" in body


def test_api_status_mtime_reload_and_profile_override(tmp_path: Path) -> None:
    write_global_config()
    app = create_app(tmp_path, profile_override="12gb")
    assert app.state.cfg.default_profile == "12gb"
    assert app.state.adapters["local"].model == "qwen2.5-coder:latest"

    client = TestClient(app, base_url="http://127.0.0.1:8787")
    first = client.get("/api/status").json()
    assert first["models"]["active_profile"] == "12gb"
    assert first["providers"]["local"]["model"] == "qwen2.5-coder:latest"

    # Mutate disk global config: change preset and 12gb coder model while keeping default_profile=6gb
    save_profile_selection("12gb", coder="qwen2.5-coder:3b", set_default=False)
    updated = client.get("/api/status").json()
    assert updated["models"]["active_profile"] == "12gb"
    assert updated["models"]["coder"] == "qwen2.5-coder:3b"
    assert updated["providers"]["local"]["model"] == "qwen2.5-coder:3b"
    assert app.state.adapters["local"].model == "qwen2.5-coder:3b"

    # Corrupt TOML mid-edit fails open to last valid config without crashing /api/status
    from aiorch.config import global_config_path

    cfg_path = global_config_path()
    valid_text = cfg_path.read_text(encoding="utf-8")
    cfg_path.write_text("broken = [toml", encoding="utf-8")
    fail_open = client.get("/api/status").json()
    assert fail_open["models"]["coder"] == "qwen2.5-coder:3b"
    cfg_path.write_text(valid_text.replace('preset = "balanced"', 'preset = "quota_saver"'), encoding="utf-8")

    # Test-injected global_cfg keeps watch_config=False
    fixed_app = create_app(tmp_path, global_cfg=_cfg(), adapters={})
    fixed_client = TestClient(fixed_app, base_url="http://127.0.0.1:8787")
    res_fixed = fixed_client.get("/api/status").json()
    assert res_fixed["preset"] == "max_quality"
    assert set(res_fixed["providers"]) == {"claude", "gemini", "local"}


def test_build_adapters_and_deterministic_none_and_hot_reload(tmp_path: Path, monkeypatch) -> None:
    from aiorch.compress.diff_compressor import run_diff_compression

    monkeypatch.setenv("LOCAL_KEY", "tok-123")
    cfg_none = GlobalConfig(local_runtime=LocalRuntimeConfig(backend="none"))
    assert build_adapters(cfg_none) == {}

    cfg_oai = GlobalConfig(
        local_runtime=LocalRuntimeConfig(
            backend="openai_compat",
            base_url="http://127.0.0.1:8080",
            api_key_env="LOCAL_KEY",
        ),
        providers={
            "custom": ProviderConfig(
                adapter="openai_compat",
                base_url="http://127.0.0.1:8090",
                model="custom-m",
                api_key_env="LOCAL_KEY",
            )
        },
    )
    built = build_adapters(cfg_oai)
    assert set(built) == {"local", "custom"}
    assert built["local"]._client.base_url == httpx.URL("http://127.0.0.1:8080/v1/")
    assert built["local"]._client.headers["authorization"] == "Bearer tok-123"
    assert built["custom"]._client.base_url == httpx.URL("http://127.0.0.1:8090/v1/")
    for ad in built.values():
        ad.close()

    init_context(tmp_path)
    save_local_runtime(backend="none")
    diff = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n" + "".join(
        f"@@ -{i},1 +{i},2 @@\n+x_{i} = {i}\n" for i in range(1, 35)
    )
    monkeypatch.setattr("aiorch.compress.diff_compressor.collect_diff", lambda *_a, **_kw: diff)
    outcome = run_diff_compression(tmp_path)
    assert outcome.model == "deterministic"
    assert any("backend is disabled ('none')" in note for note in outcome.notes)

    # Hot-reload transitions: none -> openai_compat -> ollama -> none, retiring replaced adapters safely
    write_global_config(overwrite=True)
    app = create_app(tmp_path)
    closed_ids: list[int] = []

    def spy_close(adapter) -> None:
        orig_close = adapter.close

        def _wrapped() -> None:
            closed_ids.append(id(adapter))
            orig_close()

        adapter.close = _wrapped

    with TestClient(app, base_url="http://127.0.0.1:8787") as client:
        first_local = app.state.adapters["local"]
        spy_close(first_local)
        save_local_runtime(backend="openai_compat", base_url="http://127.0.0.1:8080")
        assert client.get("/api/status").status_code == 200
        second_local = app.state.adapters["local"]
        assert second_local is not first_local
        assert id(first_local) not in closed_ids  # retired adapter stays open until lifespan exit
        spy_close(second_local)

        save_local_runtime(backend="none")
        # Chat ingress triggers hot-reload too; with no cloud providers and backend=none -> 400 routing_error
        resp = client.post(
            "/v1/chat/completions",
            json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert resp.status_code == 400
        assert "local" not in app.state.adapters
        assert id(second_local) not in closed_ids

        save_local_runtime(backend="ollama")
        assert client.get("/api/status").status_code == 200
        assert "local" in app.state.adapters

    assert id(first_local) in closed_ids
    assert id(second_local) in closed_ids


def test_at_cloud_override_fails_over_to_local_and_respects_cooldown(tmp_path: Path) -> None:
    def claude_rate_limited(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": "rate limited"}, headers={"retry-after": "30"})

    def claude_should_not_run(request: httpx.Request) -> httpx.Response:
        raise AssertionError("claude must stay skipped while in cooldown")

    def gemini_down(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "upstream down"})

    def local_ok(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "local-1",
                "object": "chat.completion",
                "choices": [
                    {"index": 0, "message": {"role": "assistant", "content": "local ok"}, "finish_reason": "stop"}
                ],
                "usage": {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6},
            },
        )

    client, calls = _client(tmp_path, {"claude": claude_rate_limited, "gemini": gemini_down, "local": local_ok}, _cfg())
    resp = client.post(
        "/v1/chat/completions",
        json={"model": "auto", "messages": [{"role": "user", "content": "@cloud hello"}]},
    )
    assert resp.status_code == 200
    assert resp.headers["x-ai-wrap-provider"] == "local"
    assert resp.headers["x-ai-wrap-route"] == "override:@cloud"
    assert resp.json()["choices"][0]["message"]["content"] == "local ok"
    assert len(calls["claude"]) == 1 and len(calls["gemini"]) == 1 and len(calls["local"]) == 1
    assert get_cooldown(tmp_path, "claude") is not None

    # Subsequent @cloud request respects active cooldowns on both claude and gemini.
    client2, calls2 = _client(
        tmp_path, {"claude": claude_should_not_run, "gemini": claude_should_not_run, "local": local_ok}, _cfg()
    )
    resp2 = client2.post(
        "/v1/chat/completions",
        json={"model": "auto", "messages": [{"role": "user", "content": "@cloud second try"}]},
    )
    assert resp2.status_code == 200
    assert resp2.headers["x-ai-wrap-provider"] == "local"
    assert len(calls2["claude"]) == 0 and len(calls2["gemini"]) == 0 and len(calls2["local"]) == 1

    # @cloud with no cloud providers still returns 400 routing_error, and @claude remains single-provider pinned.
    no_cloud_client, _ = _client(tmp_path, {"local": local_ok}, GlobalConfig(providers={}))
    no_cloud_resp = no_cloud_client.post(
        "/v1/chat/completions",
        json={"model": "auto", "messages": [{"role": "user", "content": "@cloud hello"}]},
    )
    assert no_cloud_resp.status_code == 400

    pinned_client, pinned_calls = _client(tmp_path, {"claude": claude_rate_limited, "local": local_ok}, _cfg())
    pinned_resp = pinned_client.post(
        "/v1/chat/completions",
        json={"model": "auto", "messages": [{"role": "user", "content": "@claude hello"}]},
    )
    assert pinned_resp.status_code == 503
    assert len(pinned_calls["local"]) == 0
