from __future__ import annotations

from pathlib import Path

import httpx
import pytest

import aiorch.system.probe as probemod
from aiorch.compress.backend import OpenAICompatBackend
from aiorch.compress.ollama_client import OllamaClient
from aiorch.config import (
    ConfigError,
    GlobalConfig,
    LocalRuntimeConfig,
    load_global_config,
    save_local_runtime,
    save_profile_selection,
    write_global_config,
)
from aiorch.system.models import (
    _fetch_embed_inventory,
    _fetch_inventory,
    is_embed_model,
    probe_local_models,
    switch_profile_models,
)
from aiorch.system.recommender import _is_installed, catalog_suggestions


def test_is_embed_model_and_catalog_suggestions() -> None:
    assert is_embed_model("nomic-embed-text:latest") is True
    assert is_embed_model("all-minilm") is True
    assert is_embed_model("qwen2.5-coder:7b") is False

    router_sugs = catalog_suggestions("router")
    embed_sugs = catalog_suggestions("embed_model")
    assert router_sugs and {"tag", "est_size_gb", "score", "note"} == set(router_sugs[0])
    assert embed_sugs == catalog_suggestions("embed")
    assert _is_installed("nomic-embed-text", {"nomic-embed-text:latest"}) is True
    assert _is_installed("llama3.2:3b", {"llama3.2:latest"}) is False

    with pytest.raises(ValueError, match="Unsupported model role"):
        catalog_suggestions("heavy")  # type: ignore[arg-type]


def test_probe_local_models_online_ps_error_offline_and_skip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def no_gpus(*_args, **_kwargs):
        raise AssertionError("probe_local_models must never call detect_gpus()")

    monkeypatch.setattr(probemod, "detect_gpus", no_gpus)

    # 1. Online with /api/tags + /api/ps
    def online_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/tags":
            return httpx.Response(
                200,
                json={"models": [{"name": "llama3.2:latest"}, {"name": "nomic-embed-text:latest"}]},
            )
        if req.url.path == "/api/ps":
            return httpx.Response(200, json={"models": [{"name": "llama3.2:latest"}]})
        raise AssertionError(req.url.path)

    inv = probe_local_models(tmp_path, client=OllamaClient(transport=httpx.MockTransport(online_handler)))
    assert inv["reachable"] is True and inv["error"] is None
    assert inv["chat_models"] == ["llama3.2:latest"]
    assert inv["embed_models"] == ["nomic-embed-text:latest"]
    assert inv["loaded"] == ["llama3.2:latest"]
    assert inv["suggestions"]["router"][0]["installed"] is True
    assert inv["suggestions"]["router"][0]["pull_command"] == "ollama pull llama3.2:latest"

    # 2. /api/tags ok, /api/ps raises OllamaError -> fails open for loaded=[]
    def ps_error_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "llama3.2:latest"}]})
        raise httpx.ConnectError("ps unavailable")

    inv_ps_err = probe_local_models(tmp_path, client=OllamaClient(transport=httpx.MockTransport(ps_error_handler)))
    assert inv_ps_err["reachable"] is True and inv_ps_err["loaded"] == []

    # 3. /api/tags offline (owned client path created inside _fetch_inventory)
    monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:1")
    inv_offline = probe_local_models(tmp_path, check_ollama=True)
    assert inv_offline["reachable"] is False and inv_offline["error"]
    assert inv_offline["installed"] == [] and inv_offline["loaded"] == []

    # 4. check_ollama=False skips network completely
    inv_skip = probe_local_models(tmp_path, check_ollama=False)
    assert inv_skip["reachable"] is False and inv_skip["error"] is None


def test_switch_profile_models_validation_verification_and_partition_notice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_global_config()
    (tmp_path / ".ai-context").mkdir()
    (tmp_path / ".ai-context" / "config.toml").write_text('profile = "12gb"\n', encoding="utf-8")

    def tags_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/tags":
            return httpx.Response(
                200,
                json={
                    "models": [
                        {"name": "qwen2.5-coder:7b"},
                        {"name": "mxbai-embed-large:latest"},
                        {"name": "nomic-embed-text:latest"},
                    ]
                },
            )
        raise AssertionError(req.url.path)

    client = OllamaClient(transport=httpx.MockTransport(tags_handler))

    # Unknown profile, empty updates, invalid identifier
    with pytest.raises(ConfigError, match="Unknown model profile"):
        switch_profile_models(tmp_path, profile_name="ghost", coder="qwen2.5-coder:7b", client=client)
    with pytest.raises(ConfigError, match="At least one model role"):
        switch_profile_models(tmp_path, client=client)
    with pytest.raises(ConfigError, match="Invalid coder model identifier"):
        switch_profile_models(tmp_path, coder="-bad-flag", client=client)

    # Embed model rejected on chat role
    with pytest.raises(ConfigError, match="cannot be assigned to chat role"):
        switch_profile_models(tmp_path, router="nomic-embed-text:latest", client=client)

    # Uninstalled model rejected when verify_installed=True
    with pytest.raises(ConfigError, match="not installed in Ollama"):
        switch_profile_models(tmp_path, coder="missing:latest", client=client)

    # Unreachable Ollama via owned client raises ConfigError during verify_installed=True
    save_profile_selection("6gb", ollama_base_url="http://127.0.0.1:1")
    with pytest.raises(ConfigError, match="Cannot verify installed models"):
        switch_profile_models(tmp_path, coder="qwen2.5-coder:7b", verify_installed=True)

    # Valid verified switch on repo-pinned 12gb profile preserves global default_profile="6gb"
    res = switch_profile_models(
        tmp_path,
        coder="qwen2.5-coder:7b",
        embed_model="mxbai-embed-large",
        client=client,
    )
    assert res["profile"] == "12gb"
    assert res["models"]["coder"] == "qwen2.5-coder:7b"
    assert res["cache_partition_changed"] is True
    assert "mxbai-embed-large:latest (mxbai)" in str(res["cache_notice"])
    assert load_global_config().default_profile == "6gb"

    # Switching embed on a non-effective profile does not trigger cache_partition_changed
    res_other = switch_profile_models(
        tmp_path,
        profile_name="24gb",
        embed_model="mxbai-embed-large",
        verify_installed=False,
    )
    assert res_other["cache_partition_changed"] is False and res_other["cache_notice"] is None
    client.close()


def test_models_openai_compat_split_embed_and_disabled_modes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Direct helper guards: disabled main + disabled embed
    cfg_none = GlobalConfig(local_runtime=LocalRuntimeConfig(backend="none", embed_backend="disabled"))
    assert _fetch_inventory(cfg_none, None) == (False, None, [], [])
    assert _fetch_embed_inventory(cfg_none) == (None, None, [])

    inv_none = probe_local_models(tmp_path, check_ollama=True, cfg=cfg_none)
    assert inv_none["backend"] == "none"
    assert inv_none["reachable"] is False and inv_none["embed_reachable"] is None
    assert inv_none["embed_models"] == []
    assert all(v == [] for v in dict(inv_none["suggestions"]).values())  # type: ignore[union-attr]

    # Single-model OpenAI-compat probe keeps served IDs in embed_models, skips loaded_models, and disables switching
    def single_oai_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "qwen2.5-coder-7b.gguf"}]})
        raise AssertionError(req.url.path)

    cfg_oai = GlobalConfig(local_runtime=LocalRuntimeConfig(backend="openai_compat", base_url="http://127.0.0.1:8080"))
    with OpenAICompatBackend("http://127.0.0.1:8080", transport=httpx.MockTransport(single_oai_handler)) as single_rt:
        inv_oai = probe_local_models(tmp_path, client=single_rt, cfg=cfg_oai)
    assert inv_oai["reachable"] is True and inv_oai["loaded"] == []
    assert inv_oai["embed_models"] == ["qwen2.5-coder-7b.gguf"]
    assert inv_oai["capabilities"]["can_switch_model"] is False
    assert inv_oai["capabilities"]["can_pull"] is False

    # Split embed probe via make_embed_runtime: openai_compat + split ollama (online + offline)
    save_local_runtime(backend="none", embed_backend="ollama", embed_base_url="http://127.0.0.1:11435")

    def split_ok_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "nomic-embed-text:latest"}, {"name": "qwen:latest"}]})
        return httpx.Response(200, json={"models": []})

    monkeypatch.setattr(
        "aiorch.system.models._make_embed_probe_client",
        lambda _cfg: ("ollama", OllamaClient(transport=httpx.MockTransport(split_ok_handler))),
    )
    inv_split = probe_local_models(tmp_path, check_ollama=True)
    assert inv_split["backend"] == "none" and inv_split["embed_reachable"] is True
    assert inv_split["embed_models"] == ["nomic-embed-text:latest"]

    def split_err_handler(_req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("embed down")

    monkeypatch.setattr(
        "aiorch.system.models._make_embed_probe_client",
        lambda _cfg: (
            "openai_compat",
            OpenAICompatBackend("http://127.0.0.1:8081", transport=httpx.MockTransport(split_err_handler)),
        ),
    )
    save_local_runtime(backend="none", embed_backend="openai_compat", embed_base_url="http://127.0.0.1:8081")
    inv_split_err = probe_local_models(tmp_path, check_ollama=True)
    assert inv_split_err["embed_reachable"] is False and inv_split_err["embed_error"]


def test_switch_profile_models_guards_across_backends(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_global_config(overwrite=True)

    # 1. backend="none" & embed_backend="disabled" reject verified switches unless verify_installed=False
    save_local_runtime(backend="none", embed_backend="disabled")
    with pytest.raises(ConfigError, match="Local LLM backend is disabled"):
        switch_profile_models(tmp_path, coder="qwen2.5-coder:7b", verify_installed=True)
    with pytest.raises(ConfigError, match="Local embeddings are disabled"):
        switch_profile_models(tmp_path, embed_model="nomic-embed-text", verify_installed=True)

    forced = switch_profile_models(tmp_path, embed_model="mxbai-embed-large", verify_installed=False)
    assert forced["cache_partition_changed"] is False and forced["cache_notice"] is None

    # 2. openai_compat single-model server rejects switching as server-pinned
    save_local_runtime(backend="openai_compat", base_url="http://127.0.0.1:8080", embed_backend="same")
    with OpenAICompatBackend(
        "http://127.0.0.1:8080",
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"data": [{"id": "only.gguf"}]})),
    ) as one_rt:
        with pytest.raises(ConfigError, match="server-pinned"):
            switch_profile_models(tmp_path, coder="other.gguf", client=one_rt)

    # 3. openai_compat multi-model rejects missing ID without 'ollama pull' text, accepts served IDs
    def multi_oai(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"id": "coder-a.gguf"}, {"id": "embed-b.gguf"}]})

    monkeypatch.setattr(
        "aiorch.system.models._make_probe_client",
        lambda _cfg: OpenAICompatBackend("http://127.0.0.1:8080", transport=httpx.MockTransport(multi_oai)),
    )
    with pytest.raises(ConfigError, match="is not served on http://127.0.0.1:8080"):
        switch_profile_models(tmp_path, coder="missing.gguf")

    # Non-split update touching ONLY embed_model hits non-split owned _make_probe_client branch
    ok_emb = switch_profile_models(tmp_path, embed_model="embed-b.gguf")
    assert ok_emb["models"]["embed_model"] == "embed-b.gguf"

    # Non-split chat-only update (embed_model=None) + combined chat+embed reuse cached_main without re-probing
    ok_chat = switch_profile_models(tmp_path, coder="coder-a.gguf")
    assert ok_chat["models"]["coder"] == "coder-a.gguf"
    ok_both = switch_profile_models(tmp_path, coder="coder-a.gguf", embed_model="embed-b.gguf")
    assert ok_both["models"]["coder"] == "coder-a.gguf" and ok_both["models"]["embed_model"] == "embed-b.gguf"

    # With explicit client updating ONLY embed_model (cached_main is None branch)
    with OpenAICompatBackend("http://127.0.0.1:8080", transport=httpx.MockTransport(multi_oai)) as c_only_emb:
        ok_client_emb = switch_profile_models(tmp_path, embed_model="embed-b.gguf", client=c_only_emb)
        assert ok_client_emb["models"]["embed_model"] == "embed-b.gguf"

    # 4. Split embed update hits _make_embed_probe_client branch
    save_local_runtime(
        backend="openai_compat",
        base_url="http://127.0.0.1:8080",
        embed_backend="ollama",
        embed_base_url="http://127.0.0.1:11434",
    )
    monkeypatch.setattr(
        "aiorch.system.models._make_embed_probe_client",
        lambda _cfg: (
            "ollama",
            OllamaClient(
                transport=httpx.MockTransport(
                    lambda _r: httpx.Response(200, json={"models": [{"name": "nomic-embed-text:latest"}]})
                )
            ),
        ),
    )
    ok_split = switch_profile_models(tmp_path, coder="coder-a.gguf", embed_model="nomic-embed-text")
    assert ok_split["models"]["coder"] == "coder-a.gguf"
    assert ok_split["models"]["embed_model"] == "nomic-embed-text"
