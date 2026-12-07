from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from aiorch.config import (
    ConfigError,
    global_config_path,
    load_global_config,
    load_repo_config,
    set_global_preset,
)


def test_set_global_preset_preserves_other_sections_and_comments(tmp_path: Path) -> None:
    cfg_path = global_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(
        '# header comment\ndefault_profile = "6gb"\n\n'
        '[profiles.custom]\npreset = "do_not_touch"\n\n'
        '[routing]  # inline comment\nfailover_threshold = 0.85\n',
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
