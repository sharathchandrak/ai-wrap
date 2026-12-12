from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

from aiorch import __version__

EXPECTED_VERSION = "1.1.1"


def test_versions_are_in_lockstep() -> None:
    root = Path(__file__).resolve().parents[1]

    def load_json(rel: str) -> dict:
        return json.loads((root / rel).read_text(encoding="utf-8"))

    app_ts = (root / "ui" / "mcp-app" / "src" / "app.ts").read_text(encoding="utf-8")
    app_match = re.search(r'new App\(\{ name: "ai-wrap-status", version: "([^"]+)" \}\)', app_ts)
    assert app_match, "ui/mcp-app/src/app.ts App(...) version literal not found"

    versions = {
        "pyproject.toml": tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"],
        "aiorch.__version__": __version__,
        "plugins/antigravity/plugin.json": load_json("plugins/antigravity/plugin.json")["version"],
        "src/aiorch/plugins/antigravity/plugin.json": load_json("src/aiorch/plugins/antigravity/plugin.json")[
            "version"
        ],
        "extensions/vscode/package.json": load_json("extensions/vscode/package.json")["version"],
        "ui/mcp-app/package.json": load_json("ui/mcp-app/package.json")["version"],
        "ui/mcp-app/src/app.ts": app_match.group(1),
    }
    assert len(set(versions.values())) == 1, f"Version mismatch: {versions}"
    assert __version__ == EXPECTED_VERSION

    html = (root / "src" / "aiorch" / "mcp" / "assets" / "status_app.html").read_text(encoding="utf-8")
    assert f'version:"{EXPECTED_VERSION}"' in html, "status_app.html was not rebuilt for this version"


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
    low = raw.lower()
    assert "<select" not in low and "<datalist" not in low
    for needle in (
        "updateModelContext",
        "attach-handoff-btn",
        "handoff-preview-text",
        "cooldown-custom-hours",
        "cooldown-custom-mins",
        "codex",
    ):
        assert needle in raw, f"status_app.html missing {needle}"

    src_rules = (root / "src" / "aiorch" / "plugins" / "antigravity" / "rules" / "AGENTS.md").read_text(
        encoding="utf-8"
    )
    repo_rules = (root / "plugins" / "antigravity" / "rules" / "AGENTS.md").read_text(encoding="utf-8")
    assert src_rules == repo_rules
    assert "ai-wrap check" in repo_rules

    ci = (root / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    for pkg in ("state", "compress", "cache", "mcp", "telemetry", "system", "hooks", "entrypoint"):
        assert f"'{pkg}'" in ci or pkg in {"hooks", "entrypoint"}
    assert "uv build" in ci
    assert (root / "scripts" / "install.sh").is_file()
    assert (root / "scripts" / "install.ps1").is_file()

    release = (root / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "status_app.html" in release
    assert "@vscode/vsce" in ci
    for needle in (".vsix", "gh release upload", "--repo", "VSCE_PAT", "OVSX_PAT", "GITHUB_ENV"):
        assert needle in release, needle
