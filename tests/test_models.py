from __future__ import annotations

from pathlib import Path

import httpx
import pytest

import aiorch.system.probe as probemod
from aiorch.compress.ollama_client import OllamaClient
from aiorch.config import ConfigError, load_global_config, save_profile_selection, write_global_config
from aiorch.system.models import is_embed_model, probe_local_models, switch_profile_models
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
