from __future__ import annotations

import json
from pathlib import Path


def test_vscode_extension_manifest_and_source() -> None:
    ext_dir = Path(__file__).resolve().parents[1] / "extensions" / "vscode"
    pkg = json.loads((ext_dir / "package.json").read_text(encoding="utf-8"))

    assert pkg["name"] == "ai-wrap-vscode"
    assert pkg["version"] == "0.8.5"
    assert pkg["main"] == "./out/extension.js"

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
