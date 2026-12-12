from __future__ import annotations

import json
from pathlib import Path

from aiorch import __version__


def test_vscode_extension_manifest_and_source() -> None:
    ext_dir = Path(__file__).resolve().parents[1] / "extensions" / "vscode"
    pkg = json.loads((ext_dir / "package.json").read_text(encoding="utf-8"))

    assert pkg["name"] == "ai-wrap-vscode"
    assert pkg["version"] == __version__
    assert pkg["main"] == "./out/extension.js"

    # Marketplace / Open VSX metadata and packaged assets
    assert pkg["icon"] == "media/icon.png"
    assert "Machine Learning" in pkg["categories"]
    assert pkg["bugs"]["url"].endswith("/issues")
    root = ext_dir.parents[1]
    assert (ext_dir / "LICENSE").read_text(encoding="utf-8") == (root / "LICENSE").read_text(encoding="utf-8")
    icon = (ext_dir / "media" / "icon.png").read_bytes()
    assert icon.startswith(b"\x89PNG\r\n\x1a\n")

    commands = {c["command"] for c in pkg["contributes"]["commands"]}
    assert {
        "aiWrap.showMenu",
        "aiWrap.resume",
        "aiWrap.markCooldown",
        "aiWrap.refresh",
        "aiWrap.switchPreset",
        "aiWrap.handoffUpdate",
        "aiWrap.clearCooldown",
        "aiWrap.openDashboard",
    } <= commands

    props = pkg["contributes"]["configuration"]["properties"]
    assert props["aiWrap.cliPath"]["default"] == "ai-wrap"
    assert props["aiWrap.proxyUrl"]["default"] == "http://127.0.0.1:8787"
    assert props["aiWrap.pollIntervalSeconds"]["default"] == 15

    assert (ext_dir / "tsconfig.json").is_file()
    src_dir = ext_dir / "src"
    src = (src_dir / "extension.ts").read_text(encoding="utf-8")
    assert "execFile(" in src
    assert "child_process" in src
    assert "vscode.env.clipboard.writeText" in src
    assert "--clear-cooldown" in src
    assert "createWebviewPanel" in src
    # Never use shell-interpolating exec(...) anywhere in the extension
    for ts_file in src_dir.glob("*.ts"):
        assert "exec(" not in ts_file.read_text(encoding="utf-8").replace("execFile(", ""), ts_file.name

    dashboard = (src_dir / "dashboard.ts").read_text(encoding="utf-8")
    assert "Content-Security-Policy" in dashboard and "nonce" in dashboard
    assert "innerHTML" not in dashboard
    assert "handoff-details" in dashboard
    assert "guardrails" in dashboard
    assert "active_working_set" in dashboard
    assert "known_issues" in dashboard
    assert "custom-hours" in dashboard
    assert "custom-mins" in dashboard
    assert "codex" in dashboard
    for marker in (
        "warm_context",
        "shell_guard",
        "compression_by_kind",
        "warning_details",
        "context-budget-details",
    ):
        assert marker in dashboard, marker
        assert marker in src or marker == "context-budget-details", marker
    assert ".hidden { display: none !important; }" in dashboard
    assert dashboard.index(".hidden { display: none !important; }") > dashboard.index(".custom-dur-row")
    assert '<details id="preset-details" class="preset-details">' in dashboard
    assert '<details id="preset-details" class="preset-details" open>' not in dashboard
    assert "indexOf(d.target) === -1" in dashboard
