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
    OllamaConfig,
    ProviderConfig,
    _format_toml_value,
    file_lock,
    global_config_path,
    is_local_adapter,
    load_global_config,
    load_repo_config,
    local_provider_names,
    resolve_ollama_url,
    save_profile_selection,
    set_global_preset,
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
