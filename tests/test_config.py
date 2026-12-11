from __future__ import annotations

import concurrent.futures
import os
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from aiorch.config import (
    ConfigError,
    GlobalConfig,
    LocalRuntimeConfig,
    OllamaConfig,
    ProviderConfig,
    _format_toml_value,
    _normalize_host_and_port,
    _validate_base_url,
    api_key_for,
    credentials_path,
    file_lock,
    global_config_path,
    is_local_adapter,
    load_credentials,
    load_global_config,
    load_repo_config,
    local_provider_names,
    normalize_openai_v1_url,
    resolve_embed_runtime,
    resolve_ollama_url,
    resolve_runtime_url,
    save_local_runtime,
    save_profile_selection,
    set_global_preset,
    set_shell_guard,
    write_global_config,
)


def test_set_global_preset_preserves_other_sections_and_comments(tmp_path: Path) -> None:
    cfg_path = global_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(
        '# header comment\ndefault_profile = "6gb"\n\n'
        '[profiles.custom]\npreset = "do_not_touch"\n\n'
        "[routing]  # inline comment\nfailover_threshold = 0.85\n",
        encoding="utf-8",
    )
    set_global_preset("quota_saver")
    updated = cfg_path.read_text(encoding="utf-8")
    parsed = tomllib.loads(updated)
    assert parsed["routing"]["preset"] == "quota_saver"
    assert parsed["profiles"]["custom"]["preset"] == "do_not_touch"
    assert "# inline comment" in updated

    set_global_preset("max_quality")
    assert load_global_config().routing.preset == "max_quality"


def test_set_global_preset_rejects_unknown_and_corrupt_toml(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        set_global_preset("invalid_preset")

    cfg_path = global_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text("not = [valid toml", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_global_config()

    repo_cfg = tmp_path / ".ai-context" / "config.toml"
    repo_cfg.parent.mkdir(parents=True)
    repo_cfg.write_text("bad = [toml", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_repo_config(tmp_path)


def test_default_global_toml_parses_and_documents_proxy_sections() -> None:
    from aiorch.config import DEFAULT_GLOBAL_TOML

    parsed = tomllib.loads(DEFAULT_GLOBAL_TOML)
    assert parsed["default_profile"] == "6gb"
    assert "[providers.claude]" in DEFAULT_GLOBAL_TOML
    assert "[routing]" in DEFAULT_GLOBAL_TOML
    assert "RTX 5070" not in DEFAULT_GLOBAL_TOML


def test_is_local_adapter_and_provider_names() -> None:
    cfg = GlobalConfig(
        providers={
            "claude": ProviderConfig(adapter="anthropic"),
            "remote_ollama": ProviderConfig(adapter="ollama", base_url="http://100.1.2.3:11434/v1"),
        }
    )
    assert is_local_adapter("ollama") is True
    assert is_local_adapter("anthropic") is False
    assert local_provider_names(cfg) == {"local", "remote_ollama"}


def test_resolve_ollama_url_precedence_and_normalization() -> None:
    default_cfg = GlobalConfig()
    explicit_cfg = GlobalConfig(ollama=OllamaConfig(base_url="http://127.0.0.1:1"))
    https_cfg = GlobalConfig(ollama=OllamaConfig(base_url="https://ollama.example.com/"))

    assert resolve_ollama_url(default_cfg, {}) == "http://localhost:11434"
    assert resolve_ollama_url(default_cfg, {"OLLAMA_HOST": "0.0.0.0"}) == "http://localhost:11434"
    assert resolve_ollama_url(default_cfg, {"OLLAMA_HOST": "0.0.0.0:12345"}) == "http://localhost:12345"
    assert resolve_ollama_url(default_cfg, {"OLLAMA_HOST": "::"}) == "http://localhost:11434"
    assert resolve_ollama_url(default_cfg, {"OLLAMA_HOST": "[::]:11434"}) == "http://localhost:11434"
    assert resolve_ollama_url(default_cfg, {"OLLAMA_HOST": "http://0.0.0.0:11434/"}) == "http://localhost:11434"
    assert resolve_ollama_url(default_cfg, {"OLLAMA_HOST": "10.0.0.5"}) == "http://10.0.0.5:11434"
    assert resolve_ollama_url(default_cfg, {"OLLAMA_HOST": "ftp://bad"}) == "http://localhost:11434"
    assert resolve_ollama_url(default_cfg, {"OLLAMA_HOST": "bad\nhost"}) == "http://localhost:11434"
    # Explicit non-default config wins over OLLAMA_HOST
    assert resolve_ollama_url(explicit_cfg, {"OLLAMA_HOST": "0.0.0.0:11434"}) == "http://127.0.0.1:1"
    # Explicit https scheme without port does NOT append :11434
    assert resolve_ollama_url(https_cfg, {"OLLAMA_HOST": "0.0.0.0:11434"}) == "https://ollama.example.com"


def test_format_toml_value_and_identifier_hardening() -> None:
    with pytest.raises(ConfigError):
        _format_toml_value(None)
    with pytest.raises(ConfigError):
        _format_toml_value(float("nan"))
    with pytest.raises(ConfigError):
        _format_toml_value(float("inf"))
    with pytest.raises(ConfigError):
        _format_toml_value("bad\n[evil]")
    with pytest.raises(ConfigError):
        _format_toml_value("bad\x00value")

    for bad_prof in ("", "bad.name", "-flag", "bad\n[sec]"):
        with pytest.raises(ConfigError):
            save_profile_selection(bad_prof, router="llama3.2:latest")
    for bad_model in ("", "-leading-dash", "bad\n[sec]"):
        with pytest.raises(ConfigError):
            save_profile_selection("6gb", router=bad_model)
    for bad_url in ("", "ftp://localhost:11434", "http://bad host:11434"):
        with pytest.raises(ConfigError):
            save_profile_selection("6gb", ollama_base_url=bad_url)
    with pytest.raises(ConfigError):
        save_profile_selection("unknown_profile", set_default=True)


def test_save_profile_selection_preserves_default_and_materializes_profiles() -> None:
    cfg_path = global_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    # Minimal [profiles]-less TOML (like scripts/e2e_lifecycle.py:650)
    cfg_path.write_text('default_profile = "6gb"\n\n[ollama]\nbase_url = "http://127.0.0.1:11434"\n', encoding="utf-8")

    save_profile_selection("12gb", coder="qwen2.5-coder:7b", set_default=False)
    cfg = load_global_config()
    assert cfg.default_profile == "6gb"
    assert cfg.profile("12gb").coder == "qwen2.5-coder:7b"
    assert cfg.profile("12gb").max_loaded_models == 2
    assert cfg.profile("6gb").embed_num_gpu == 0
    assert "cpu" in cfg.profiles
    assert "24gb" in cfg.profiles


def test_config_locking_concurrent_and_windows_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_global_config()

    def worker(idx: int) -> None:
        if idx % 2 == 0:
            set_global_preset("balanced" if idx % 4 == 0 else "quota_saver")
        else:
            save_profile_selection("12gb", router="llama3.2:latest", set_default=False)

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(worker, range(12)))
    assert tomllib.loads(global_config_path().read_text(encoding="utf-8"))["default_profile"] == "6gb"

    attempts = {"n": 0}
    unlocked = {"n": 0}

    def fake_locking(_fd: int, mode: int, _nbytes: int) -> None:
        if mode == 2:  # LK_NBLCK / LK_UNLCK check below
            attempts["n"] += 1
            if attempts["n"] < 3:
                raise OSError("busy")
        elif mode == 0:
            unlocked["n"] += 1

    fake_msvcrt = SimpleNamespace(LK_NBLCK=2, LK_UNLCK=0, locking=fake_locking)
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setitem(sys.modules, "msvcrt", fake_msvcrt)
    monkeypatch.setattr("aiorch.config.time.sleep", lambda _d: None)
    with file_lock(tmp_path / "retry.lock", timeout_s=0.5):
        pass
    assert attempts["n"] == 3
    assert unlocked["n"] == 1

    def always_busy(_fd: int, mode: int, _nbytes: int) -> None:
        if mode == 2:
            raise OSError("locked")

    monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace(LK_NBLCK=2, LK_UNLCK=0, locking=always_busy))
    ticks = iter([0.0, 0.0, 0.2])
    monkeypatch.setattr("aiorch.config.time.monotonic", lambda: next(ticks))
    with pytest.raises(TimeoutError):
        with file_lock(tmp_path / "timeout.lock", timeout_s=0.1):
            pass


def test_url_validation_normalization_and_local_adapters() -> None:
    assert _normalize_host_and_port("", default_port=None) is None
    assert _normalize_host_and_port("http://[::1", default_port=None) is None
    assert _normalize_host_and_port("ftp://127.0.0.1:8080", default_port=None) is None
    assert _normalize_host_and_port("http://user:pw@127.0.0.1:8080", default_port=None) is None
    assert _normalize_host_and_port("http://127.0.0.1:8080?x=1", default_port=None) is None
    assert _normalize_host_and_port("http://127.0.0.1:8080#frag", default_port=None) is None
    assert _normalize_host_and_port("http://0.0.0.0:8080/v1/", default_port=None) == "http://localhost:8080/v1"
    assert _normalize_host_and_port("http://[::]:8080", default_port=None) == "http://localhost:8080"
    assert _normalize_host_and_port("http://[::1]", default_port=11434) == "http://[::1]:11434"

    with pytest.raises(ConfigError, match="Invalid runtime base_url"):
        _validate_base_url("not a url")
    assert normalize_openai_v1_url("http://127.0.0.1:8080/") == "http://127.0.0.1:8080/v1"
    assert normalize_openai_v1_url("http://127.0.0.1:8080/v1/") == "http://127.0.0.1:8080/v1"
    assert normalize_openai_v1_url("http://127.0.0.1:8080/custom/v1") == "http://127.0.0.1:8080/custom/v1"
    assert normalize_openai_v1_url("http://127.0.0.1:8080/custom") == "http://127.0.0.1:8080/custom/v1"

    assert is_local_adapter("ollama") is True
    assert is_local_adapter("openai_compat") is True
    assert is_local_adapter("anthropic") is False
    cfg_names = GlobalConfig(
        providers={
            "llamacpp": ProviderConfig(adapter="openai_compat"),
            "cloud": ProviderConfig(adapter="gemini"),
        }
    )
    assert local_provider_names(cfg_names) == {"local", "llamacpp"}


def test_local_runtime_config_resolution_and_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    rt = LocalRuntimeConfig(
        backend="openai_compat",
        base_url=" http://0.0.0.0:8080/ ",
        api_key_env=" LOCAL_TOKEN ",
        embed_backend="openai_compat",
        embed_base_url="http://127.0.0.1:8081/v1/",
    )
    assert rt.base_url == "http://localhost:8080"
    assert rt.embed_base_url == "http://127.0.0.1:8081/v1"
    assert rt.api_key_env == "LOCAL_TOKEN"

    rt_empty = LocalRuntimeConfig()
    assert rt_empty.base_url == "" and rt_empty.embed_base_url == ""

    with pytest.raises(ValueError, match="Invalid env var name"):
        LocalRuntimeConfig(api_key_env="sk-live-secret")

    assert resolve_runtime_url(None, {}) == "http://localhost:11434"
    assert resolve_runtime_url(GlobalConfig(local_runtime=LocalRuntimeConfig(backend="none"))) == ""
    assert (
        resolve_runtime_url(GlobalConfig(local_runtime=LocalRuntimeConfig(backend="openai_compat")))
        == "http://127.0.0.1:8080"
    )
    assert (
        resolve_runtime_url(
            GlobalConfig(local_runtime=LocalRuntimeConfig(backend="openai_compat", base_url="http://127.0.0.1:9000"))
        )
        == "http://127.0.0.1:9000"
    )

    assert resolve_embed_runtime(GlobalConfig(local_runtime=LocalRuntimeConfig(embed_backend="disabled"))) is None
    assert (
        resolve_embed_runtime(GlobalConfig(local_runtime=LocalRuntimeConfig(backend="none", embed_backend="same")))
        is None
    )
    assert resolve_embed_runtime(
        GlobalConfig(local_runtime=LocalRuntimeConfig(backend="none", embed_backend="ollama")), {}
    ) == ("ollama", "http://localhost:11434", "")
    assert resolve_embed_runtime(
        GlobalConfig(
            local_runtime=LocalRuntimeConfig(
                backend="openai_compat",
                base_url="http://127.0.0.1:8080",
                api_key_env="LOCAL_KEY",
                embed_backend="same",
            )
        )
    ) == ("openai_compat", "http://127.0.0.1:8080", "LOCAL_KEY")
    assert resolve_embed_runtime(
        GlobalConfig(
            local_runtime=LocalRuntimeConfig(
                backend="openai_compat",
                base_url="http://127.0.0.1:8080",
                api_key_env="LOCAL_KEY",
                embed_backend="openai_compat",
                embed_base_url="http://127.0.0.1:8081",
            )
        )
    ) == ("openai_compat", "http://127.0.0.1:8081", "")
    assert resolve_embed_runtime(
        GlobalConfig(local_runtime=LocalRuntimeConfig(backend="ollama", embed_backend="openai_compat"))
    ) == ("openai_compat", "http://127.0.0.1:8080", "")

    assert load_credentials() == {}
    cred_file = credentials_path()
    cred_file.parent.mkdir(parents=True, exist_ok=True)
    cred_file.write_text(
        "# comment\n\nINVALID\nEMPTY=\n=no_key\nFOO = \"from_file\"\nBAR='bar_val'\n", encoding="utf-8"
    )
    assert load_credentials() == {"FOO": "from_file", "BAR": "bar_val"}
    assert api_key_for("   ") is None
    assert api_key_for("FOO") == "from_file"
    monkeypatch.setenv("FOO", "from_env")
    assert api_key_for("FOO") == "from_env"
    assert api_key_for("MISSING") is None


def test_save_local_runtime_round_trip_and_guards() -> None:
    path = save_local_runtime(
        backend="openai_compat",
        base_url="http://127.0.0.1:8080/",
        api_key_env="LLAMA_API_KEY",
        embed_backend="ollama",
        embed_base_url="http://127.0.0.1:11434",
    )
    cfg = load_global_config()
    assert cfg.local_runtime.backend == "openai_compat"
    assert cfg.local_runtime.base_url == "http://127.0.0.1:8080"
    assert cfg.local_runtime.api_key_env == "LLAMA_API_KEY"
    assert cfg.local_runtime.embed_backend == "ollama"
    assert cfg.local_runtime.embed_base_url == "http://127.0.0.1:11434"

    # No-op save keeps file intact; switching away from openai_compat clears base_url
    save_local_runtime()
    save_local_runtime(backend="ollama", embed_base_url="")
    cfg2 = load_global_config()
    assert cfg2.local_runtime.backend == "ollama"
    assert cfg2.local_runtime.base_url == ""
    assert cfg2.local_runtime.embed_base_url == ""

    with pytest.raises(ConfigError, match="Unknown local_runtime backend"):
        save_local_runtime(backend="vllm")
    with pytest.raises(ConfigError, match="Unknown embed_backend"):
        save_local_runtime(embed_backend="bad")
    with pytest.raises(ConfigError, match="applies only when backend is 'openai_compat'"):
        save_local_runtime(backend="ollama", base_url="http://127.0.0.1:8080")
    with pytest.raises(ConfigError, match="Invalid env var name"):
        save_local_runtime(api_key_env="bad env")
    with pytest.raises(ConfigError, match="cannot be set when embeddings are disabled"):
        save_local_runtime(backend="none", embed_backend="disabled", embed_base_url="http://127.0.0.1:8081")

    path.write_text("broken = [", encoding="utf-8")
    with pytest.raises(ConfigError, match="Invalid global config"):
        save_local_runtime(backend="none")


def test_setup_config_default_and_set_shell_guard_preserves_sections() -> None:
    assert GlobalConfig().setup.shell_guard is False

    cfg_path = global_config_path()
    # Creates default global config when absent and persists [setup].shell_guard = true
    assert set_shell_guard(True) == cfg_path
    assert load_global_config().setup.shell_guard is True

    # Preserves comments, [profiles.*], [local_runtime], and [routing] when toggling
    cfg_path.write_text(
        '# keep top comment\ndefault_profile = "12gb"\n\n'
        '[local_runtime]\nbackend = "openai_compat"\nbase_url = "http://127.0.0.1:8080"\n\n'
        '[profiles.custom]\nrouter = "llama3.2:latest"\n\n'
        '[routing]\npreset = "quota_saver"\n',
        encoding="utf-8",
    )
    set_shell_guard(True)
    updated_on = cfg_path.read_text(encoding="utf-8")
    parsed_on = tomllib.loads(updated_on)
    assert parsed_on["setup"]["shell_guard"] is True
    assert parsed_on["local_runtime"]["base_url"] == "http://127.0.0.1:8080"
    assert parsed_on["profiles"]["custom"]["router"] == "llama3.2:latest"
    assert parsed_on["routing"]["preset"] == "quota_saver"
    assert "# keep top comment" in updated_on
    assert load_global_config().setup.shell_guard is True

    set_shell_guard(False)
    parsed_off = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    assert parsed_off["setup"]["shell_guard"] is False
    assert parsed_off["local_runtime"]["backend"] == "openai_compat"
    assert load_global_config().setup.shell_guard is False
