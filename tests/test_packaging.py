from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aiorch import __version__
from aiorch.cli import app

ROOT = Path(__file__).resolve().parents[1]
runner = CliRunner()


def _load_bump_version():
    path = ROOT / "scripts" / "bump_version.py"
    assert path.is_file(), "scripts/bump_version.py is missing"
    spec = importlib.util.spec_from_file_location("_test_script_bump_version", path)
    assert spec is not None and spec.loader is not None
    module = sys.modules.get(spec.name) or importlib.util.module_from_spec(spec)
    if spec.name not in sys.modules:
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
    return module


def test_versions_are_in_lockstep() -> None:
    versions = _load_bump_version().read_versions(ROOT)
    expected = versions["pyproject.toml (project.version)"]
    assert set(versions.values()) == {expected}, (
        f"Version mismatch: {versions}. Fix: python scripts/bump_version.py set {expected}"
    )
    assert __version__ == expected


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
    assert "scripts/bump_version.py check" in release
    assert "npx --no-install vsce package" in ci
    for needle in (".vsix", "gh release upload", "--repo", "VSCE_PAT", "OVSX_PAT"):
        assert needle in release, needle


def test_frozen_binary_serve_hint_points_to_the_python_package(tmp_path: Path, monkeypatch) -> None:
    import builtins

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "uvicorn" or name.startswith("aiorch.proxy"):
            raise ImportError("no uvicorn")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    result = runner.invoke(app, ["serve", "--path", str(tmp_path)])
    assert result.exit_code == 1
    output = " ".join(result.output.split())  # Rich wraps at 80 columns
    assert "uvx --from 'ai-wrap[proxy]' ai-wrap serve" in output
    assert "pip install" not in output


def test_dashboard_webview_sets_no_local_resource_roots() -> None:
    source = (ROOT / "extensions" / "vscode" / "src" / "extension.ts").read_text(encoding="utf-8")
    start = source.index('createWebviewPanel("aiWrapDashboard"')
    options = source[start : source.index("});", start)]
    assert "localResourceRoots: []" in options


def test_text_docs_are_utf8() -> None:
    """Context files and docs are read as strict UTF-8 by the MCP tools, so each must decode and carry no BOM."""
    files = {
        *(ROOT / ".ai-context").glob("*.md"),
        *(ROOT / ".ai-context").glob("*.json"),
        *ROOT.glob("*.md"),
        *(ROOT / "docs").rglob("*.md"),
        *(ROOT / "extensions" / "vscode").glob("*.md"),
    }
    assert len(files) > 10
    for path in sorted(files):
        data = path.read_bytes()
        assert not data.startswith(b"\xef\xbb\xbf"), f"{path.relative_to(ROOT)} starts with a byte order mark"
        try:
            data.decode("utf-8")
        except UnicodeDecodeError as exc:
            pytest.fail(f"{path.relative_to(ROOT)} is not valid UTF-8: {exc}")
