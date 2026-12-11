"""Tests for LocalRuntime protocol, OpenAICompatBackend, capabilities, and D5 isolation."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import httpx
import pytest
from pydantic import BaseModel

from aiorch.compress.backend import (
    OLLAMA_CAPABILITIES,
    LocalRuntimeError,
    ModelNotFoundError,
    OllamaBackend,
    OpenAICompatBackend,
    RuntimeOfflineError,
    StructuredOutputError,
    build_capabilities,
    canonical_model_id,
)
from aiorch.config import GlobalConfig, LocalRuntimeConfig


class _SampleOut(BaseModel):
    answer: str


def _sse(events: list[str], *, done: bool = True) -> bytes:
    lines = [f"data: {item}" for item in events]
    if done:
        lines.append("data: [DONE]")
    return ("\n".join(lines) + "\n").encode("utf-8")


def test_canonical_model_id_and_capabilities_matrix() -> None:
    assert canonical_model_id("  ", "ollama") == ""
    assert canonical_model_id("qwen3:4b", "ollama") == "qwen3:4b"
    assert canonical_model_id("qwen3", "ollama") == "qwen3:latest"
    assert canonical_model_id("model.gguf", "openai_compat") == "model.gguf"
    assert canonical_model_id("llama-3.2", "openai_compat") == "llama-3.2"

    cfg_none = GlobalConfig(local_runtime=LocalRuntimeConfig(backend="none", embed_backend="same"))
    caps_none = build_capabilities(cfg_none)
    assert caps_none.backend == "none"
    assert caps_none.can_embed is False
    assert caps_none.can_switch_embed is False

    cfg_dis = GlobalConfig(local_runtime=LocalRuntimeConfig(backend="ollama", embed_backend="disabled"))
    caps_dis = build_capabilities(cfg_dis)
    assert caps_dis.backend == "ollama"
    assert caps_dis.can_embed is False
    assert caps_dis.can_switch_embed is False

    cfg_none_ollama_emb = GlobalConfig(local_runtime=LocalRuntimeConfig(backend="none", embed_backend="ollama"))
    caps_none_emb = build_capabilities(cfg_none_ollama_emb)
    assert caps_none_emb.can_embed is True
    assert caps_none_emb.can_switch_embed is True

    cfg_oai_same = GlobalConfig(local_runtime=LocalRuntimeConfig(backend="openai_compat", embed_backend="same"))
    assert build_capabilities(cfg_oai_same, installed_count=1).can_switch_model is False
    assert build_capabilities(cfg_oai_same, installed_count=2).can_switch_embed is True

    cfg_ollama_split = GlobalConfig(
        local_runtime=LocalRuntimeConfig(
            backend="ollama",
            embed_backend="openai_compat",
            embed_base_url="http://127.0.0.1:8081",
        )
    )
    caps_split = build_capabilities(cfg_ollama_split, split_embed_count=2)
    assert caps_split == OLLAMA_CAPABILITIES or (caps_split.backend == "ollama" and caps_split.can_switch_embed)
    assert build_capabilities(cfg_ollama_split, split_embed_count=1).can_switch_embed is False

    assert OllamaBackend("http://127.0.0.1:11434").capabilities == OLLAMA_CAPABILITIES


def test_openai_compat_models_and_ensure_model_paths() -> None:
    seen_auth: list[str | None] = []
    seen_paths: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen_auth.append(req.headers.get("authorization"))
        seen_paths.append(req.url.path)
        return httpx.Response(200, json={"data": [{"id": "model-b"}, {"id": "nomic-embed-text:latest"}]})

    with OpenAICompatBackend(
        "http://127.0.0.1:8080/custom", api_key="secret", transport=httpx.MockTransport(handler)
    ) as rt:
        assert rt.base_url == "http://127.0.0.1:8080/custom/v1"
        assert rt.capabilities.backend == "openai_compat"
        assert rt.loaded_models() == set()
        assert rt.list_models() == ["model-b", "nomic-embed-text:latest"]
        assert seen_auth[-1] == "Bearer secret"
        assert seen_paths[-1] == "/custom/v1/models"
        # Uses cached models without another HTTP call, and matches ollama untagged form
        assert rt.ensure_model("nomic-embed-text") == "nomic-embed-text:latest"
        assert rt.ensure_model("model-b") == "model-b"
        assert len(seen_paths) == 1
        with pytest.raises(ModelNotFoundError, match="Available:"):
            rt.ensure_model("org/missing")
        with pytest.raises(ModelNotFoundError):
            rt.ensure_model("other-missing")

    # Single-model resolution + empty list fail-open + 404/405 fail-open
    with OpenAICompatBackend(
        "http://127.0.0.1:8080/v1",
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"data": [{"id": "only-model.gguf"}]})),
    ) as single_rt:
        assert single_rt.ensure_model("qwen3:4b") == "only-model.gguf"

    with OpenAICompatBackend(
        "http://127.0.0.1:8080",
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"data": []})),
    ) as empty_rt:
        assert empty_rt.ensure_model("qwen3:4b") == "qwen3:4b"

    with OpenAICompatBackend(
        "http://127.0.0.1:8080",
        transport=httpx.MockTransport(lambda _r: httpx.Response(404, json={"error": "no /models"})),
    ) as no_models_rt:
        assert no_models_rt.ensure_model("qwen3:4b") == "qwen3:4b"
        with pytest.raises(LocalRuntimeError, match="HTTP 404"):
            no_models_rt.list_models()


def test_openai_compat_models_errors() -> None:
    def raise_exc(exc: Exception) -> OpenAICompatBackend:
        def _h(_r: httpx.Request) -> httpx.Response:
            raise exc

        return OpenAICompatBackend("http://127.0.0.1:8080", transport=httpx.MockTransport(_h))

    for exc in (httpx.ConnectError("down"), httpx.ReadTimeout("slow"), httpx.HTTPError("boom")):
        with raise_exc(exc) as rt, pytest.raises(RuntimeOfflineError):
            rt.list_models()

    for status, body, err_cls in (
        (401, "nope", LocalRuntimeError),
        (403, "forbidden", LocalRuntimeError),
        (429, "rate", RuntimeOfflineError),
        (501, "not impl", RuntimeOfflineError),
        (500, "crash", RuntimeOfflineError),
    ):
        with OpenAICompatBackend(
            "http://127.0.0.1:8080",
            transport=httpx.MockTransport(lambda _r, s=status, b=body: httpx.Response(s, text=b)),
        ) as rt:
            with pytest.raises(err_cls):
                rt.list_models()
            if status == 500:
                with pytest.raises(LocalRuntimeError, match="HTTP 404"):
                    rt._map_status_error(404, "generic 404")

    with OpenAICompatBackend(
        "http://127.0.0.1:8080",
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, content=b"not-json")),
    ) as bad_json:
        with pytest.raises(LocalRuntimeError, match="non-JSON"):
            bad_json.list_models()

    with OpenAICompatBackend(
        "http://127.0.0.1:8080",
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"data": "bad"})),
    ) as bad_shape:
        with pytest.raises(LocalRuntimeError, match="Unexpected /models"):
            bad_shape.list_models()


def test_openai_compat_chat_streaming_non_sse_and_downgrade_persistence() -> None:
    payloads: list[dict] = []
    step = {"i": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "served-model.gguf"}]})
        body = json.loads(req.content)
        payloads.append(body)
        step["i"] += 1
        i = step["i"]
        if i == 1:
            return httpx.Response(400, text="unsupported stream_options")
        if i == 2:
            return httpx.Response(422, text="json_schema unsupported")
        if i == 3:
            # G2 attempt 1: invalid JSON forces second attempt, which must keep downgraded flags
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=b": keepalive\n\n"
                + _sse(
                    [
                        "",
                        json.dumps({"choices": [{"delta": "bad-type"}]}),
                        json.dumps({"choices": [{"delta": {"role": "assistant"}}]}),
                        json.dumps({"choices": [{"delta": {"content": "{not json"}}]}),
                    ]
                ),
            )
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=_sse(
                [
                    json.dumps({"choices": [{"delta": {"content": "<think>t</think>```json\n"}}]}),
                    json.dumps({"choices": [{"delta": {"content": '{"answer":"ok"}```'}}]}),
                    json.dumps({"choices": [], "usage": {"prompt_tokens": 11, "completion_tokens": 7}}),
                ],
                done=False,
            ),
        )

    with OpenAICompatBackend("http://127.0.0.1:8080", transport=httpx.MockTransport(handler)) as rt:
        out, stats, attempts = rt.chat_structured(
            model="qwen3:4b",
            system="sys",
            user="usr",
            response_model=_SampleOut,
        )
    assert out.answer == "ok"
    assert attempts == 2
    assert stats.prompt_tokens == 11 and stats.eval_tokens == 7
    assert len(payloads) == 4
    assert payloads[0]["stream_options"] == {"include_usage": True}
    assert payloads[0]["response_format"]["type"] == "json_schema"
    assert "stream_options" not in payloads[1] and payloads[1]["response_format"]["type"] == "json_schema"
    assert "stream_options" not in payloads[2] and payloads[2]["response_format"] == {"type": "json_object"}
    assert "stream_options" not in payloads[3] and payloads[3]["response_format"] == {"type": "json_object"}

    # Generic fallback path: json_schema fails first, then remaining stream_options, then 400 error
    seq = iter(
        [
            httpx.Response(400, text="bad response_format"),
            httpx.Response(400, text="still rejecting"),
            httpx.Response(400, text="permanent 400"),
        ]
    )
    with OpenAICompatBackend(
        "http://127.0.0.1:8080",
        transport=httpx.MockTransport(lambda r: httpx.Response(404) if r.url.path.endswith("/models") else next(seq)),
    ) as rt_fail:
        with pytest.raises(LocalRuntimeError, match="HTTP 400"):
            rt_fail.chat_structured(model="m", system="s", user="u", response_model=_SampleOut)

    # Non-SSE application/json fallback
    with OpenAICompatBackend(
        "http://127.0.0.1:8080",
        transport=httpx.MockTransport(
            lambda r: (
                httpx.Response(404)
                if r.url.path.endswith("/models")
                else httpx.Response(
                    200,
                    headers={"content-type": "application/json"},
                    json={"choices": [{"message": {"content": '{"answer":"json"}'}}], "usage": {"prompt_tokens": 3}},
                )
            )
        ),
    ) as rt_json:
        res_json, st_json, att_json = rt_json.chat_structured(
            model="m", system="s", user="u", response_model=_SampleOut
        )
        assert res_json.answer == "json" and st_json.prompt_tokens == 3 and att_json == 1


def test_openai_compat_chat_error_paths() -> None:
    # Context overflow 400 must fail fast without retrying json_object
    calls = {"n": 0}

    def overflow_handler(r: httpx.Request) -> httpx.Response:
        if r.url.path.endswith("/models"):
            return httpx.Response(404)
        calls["n"] += 1
        return httpx.Response(400, text="exceeds n_ctx")

    with OpenAICompatBackend("http://127.0.0.1:8080", transport=httpx.MockTransport(overflow_handler)) as rt:
        with pytest.raises(LocalRuntimeError, match="n_ctx"):
            rt.chat_structured(model="m", system="s", user="u", response_model=_SampleOut)
    assert calls["n"] == 1

    # SSE stream error object, non-JSON SSE line, invalid non-SSE JSON, 404 model missing, StructuredOutputError
    for resp, err_cls in (
        (httpx.Response(200, headers={"content-type": "application/json"}, content=b"bad"), LocalRuntimeError),
        (
            httpx.Response(200, headers={"content-type": "text/event-stream"}, content=_sse(['{"error":"boom"}'])),
            LocalRuntimeError,
        ),
        (
            httpx.Response(200, headers={"content-type": "text/event-stream"}, content=_sse(["not-json"])),
            LocalRuntimeError,
        ),
        (httpx.Response(404, text="unknown endpoint"), ModelNotFoundError),
    ):
        with OpenAICompatBackend(
            "http://127.0.0.1:8080",
            transport=httpx.MockTransport(
                lambda r, rsp=resp: httpx.Response(404) if r.url.path.endswith("/models") else rsp
            ),
        ) as rt_err:
            with pytest.raises(err_cls):
                rt_err.chat_structured(model="m", system="s", user="u", response_model=_SampleOut)

    # Twice invalid -> StructuredOutputError
    with OpenAICompatBackend(
        "http://127.0.0.1:8080",
        transport=httpx.MockTransport(
            lambda r: (
                httpx.Response(404)
                if r.url.path.endswith("/models")
                else httpx.Response(
                    200,
                    headers={"content-type": "application/json"},
                    json={"choices": [{"message": {"content": '{"bad":1}'}}]},
                )
            )
        ),
    ) as rt_invalid:
        with pytest.raises(StructuredOutputError, match="twice"):
            rt_invalid.chat_structured(model="m", system="s", user="u", response_model=_SampleOut)

    # Stream transport errors
    for exc in (httpx.ConnectError("down"), httpx.ReadTimeout("slow"), httpx.HTTPError("net")):
        with OpenAICompatBackend(
            "http://127.0.0.1:8080",
            transport=httpx.MockTransport(
                lambda r, e=exc: httpx.Response(404) if r.url.path.endswith("/models") else (_ for _ in ()).throw(e)
            ),
        ) as rt_net:
            with pytest.raises(RuntimeOfflineError):
                rt_net.chat_structured(model="m", system="s", user="u", response_model=_SampleOut)


def test_openai_compat_embed_paths() -> None:
    def ok_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "nomic-embed.gguf"}]})
        return httpx.Response(
            200,
            json={"data": [{"index": 1, "embedding": [0.2, 0.3]}, {"index": 0, "embedding": [0.1, 0.9]}]},
        )

    with OpenAICompatBackend("http://127.0.0.1:8080", transport=httpx.MockTransport(ok_handler)) as rt:
        vecs = rt.embed(model="nomic-embed-text", inputs=["a", "b"])
    assert vecs == [[0.1, 0.9], [0.2, 0.3]]

    # 501 stays LocalRuntimeError; 500 becomes RuntimeOfflineError
    for status, cls in ((501, LocalRuntimeError), (500, RuntimeOfflineError)):
        with OpenAICompatBackend(
            "http://127.0.0.1:8080",
            transport=httpx.MockTransport(
                lambda r, s=status: (
                    httpx.Response(404) if r.url.path.endswith("/models") else httpx.Response(s, text="e")
                )
            ),
        ) as rt_err:
            with pytest.raises(cls):
                rt_err.embed(model="m", inputs="hello")

    for resp in (
        httpx.Response(200, content=b"not-json"),
        httpx.Response(200, json={"data": []}),
        httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0]}, {"index": 1, "embedding": [2.0]}]}),
    ):
        with OpenAICompatBackend(
            "http://127.0.0.1:8080",
            transport=httpx.MockTransport(
                lambda r, rsp=resp: httpx.Response(404) if r.url.path.endswith("/models") else rsp
            ),
        ) as rt_bad:
            with pytest.raises(LocalRuntimeError):
                rt_bad.embed(model="m", inputs="single")

    for exc in (httpx.ConnectError("down"), httpx.ReadTimeout("slow"), httpx.HTTPError("net")):
        with OpenAICompatBackend(
            "http://127.0.0.1:8080",
            transport=httpx.MockTransport(
                lambda r, e=exc: httpx.Response(404) if r.url.path.endswith("/models") else (_ for _ in ()).throw(e)
            ),
        ) as rt_net:
            with pytest.raises(RuntimeOfflineError):
                rt_net.embed(model="m", inputs="single")


def test_d5_isolation_ast_guard() -> None:
    src_root = Path(__file__).resolve().parents[1] / "src" / "aiorch"
    targets: list[Path] = [src_root / "hooks.py"]
    for sub in ("state", "compress", "cache", "telemetry", "system", "mcp"):
        targets.extend(sorted((src_root / sub).rglob("*.py")))

    violations: list[str] = []
    for path in targets:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith(("aiorch.proxy", "aiorch.router")):
                        violations.append(f"{path}:{node.lineno} import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module.startswith(("aiorch.proxy", "aiorch.router")):
                    violations.append(f"{path}:{node.lineno} from {node.module}")
    assert violations == []
