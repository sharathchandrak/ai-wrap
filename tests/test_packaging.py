from __future__ import annotations

import json
import tomllib
from pathlib import Path

from aiorch import __version__


def test_versions_are_in_lockstep() -> None:
    root = Path(__file__).resolve().parents[1]
    pyproject_ver = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    plugin_ver = json.loads((root / "plugins" / "antigravity" / "plugin.json").read_text(encoding="utf-8"))["version"]
    vscode_ver = json.loads((root / "extensions" / "vscode" / "package.json").read_text(encoding="utf-8"))["version"]
    mcp_app_ver = json.loads((root / "ui" / "mcp-app" / "package.json").read_text(encoding="utf-8"))["version"]

    versions = {
        "pyproject.toml": pyproject_ver,
        "aiorch.__version__": __version__,
        "plugins/antigravity/plugin.json": plugin_ver,
        "extensions/vscode/package.json": vscode_ver,
        "ui/mcp-app/package.json": mcp_app_ver,
    }
    assert len(set(versions.values())) == 1, f"Version mismatch: {versions}"
    assert pyproject_ver == "0.8.5"


def test_packaged_assets_and_ci_d5_boundary() -> None:
    root = Path(__file__).resolve().parents[1]
    assert (root / "src" / "aiorch" / "py.typed").is_file()
    assert (root / "src" / "aiorch" / "plugins" / "antigravity" / "hooks.json").is_file()
    assert (root / "src" / "aiorch" / "plugins" / "antigravity" / "plugin.json").is_file()

    app_html = root / "src" / "aiorch" / "mcp" / "assets" / "status_app.html"
    assert app_html.is_file()
    raw = app_html.read_text(encoding="utf-8")
    assert raw.startswith("<!doctype html>")
    assert len(raw.encode("utf-8")) < 1024 * 1024

    ci = (root / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    for pkg in ("state", "compress", "cache", "mcp", "telemetry", "system", "hooks", "entrypoint"):
        assert f"'{pkg}'" in ci or pkg in {"hooks", "entrypoint"}
    assert "uv build" in ci
    assert (root / "scripts" / "install.sh").is_file()
    assert (root / "scripts" / "install.ps1").is_file()

    release = (root / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "status_app.html" in release
