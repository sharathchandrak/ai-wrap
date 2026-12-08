from __future__ import annotations

import json
import sys
from pathlib import Path

from typer.testing import CliRunner

from aiorch.cli import app
from aiorch.config import load_global_config, save_profile_selection
from aiorch.state.schema import Stack
from aiorch.state.tier0 import detect_checks
from aiorch.system.ide_wire import wire_ide_mcp
from aiorch.system.probe import GpuInfo, MachineReport, OllamaStatus

runner = CliRunner()


def test_save_profile_selection_validates_and_preserves_comments(tmp_path: Path) -> None:
    path = save_profile_selection(
        "cpu",
        router="qwen2.5-coder:1.5b",
        coder="qwen2.5-coder:1.5b",
        embed_model="nomic-embed-text",
        ollama_base_url="http://127.0.0.1:11434",
    )
    cfg = load_global_config()
    assert cfg.default_profile == "cpu"
    assert cfg.ollama.base_url == "http://127.0.0.1:11434"
    assert cfg.profile("cpu").coder == "qwen2.5-coder:1.5b"
    assert "# Profile for 20 GB+ VRAM GPUs" in path.read_text(encoding="utf-8")


def test_wire_ide_mcp_preserves_existing_servers_and_writes_backup(tmp_path: Path) -> None:
    cfg = tmp_path / ".vscode" / "mcp.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(json.dumps({"servers": {"other": {"command": "echo"}}}), encoding="utf-8")

    dry = wire_ide_mcp("vscode", tmp_path, config_path=cfg, dry_run=True)
    assert dry["dry_run"] is True and not cfg.with_name("mcp.json.ai-wrap.bak").exists()

    res = wire_ide_mcp("vscode", tmp_path, config_path=cfg, dry_run=False)
    assert res["backup"] is not None and Path(res["backup"]).is_file()
    merged = json.loads(cfg.read_text(encoding="utf-8"))
    assert "other" in merged["servers"] and "ai-wrap" in merged["servers"]


def test_toolchain_aware_tier0_detection(tmp_path: Path, monkeypatch) -> None:
    # Poetry repo
    poetry_repo = tmp_path / "poetry_app"
    poetry_repo.mkdir()
    (poetry_repo / "poetry.lock").write_text("", encoding="utf-8")
    monkeypatch.setattr("aiorch.state.tier0.shutil.which", lambda name: f"/bin/{name}" if name == "poetry" else None)
    py_checks = detect_checks(poetry_repo, Stack.PYTHON)
    assert py_checks["tests"] == ["poetry", "run", "pytest"]

    # Local .venv repo when no uv/poetry
    venv_repo = tmp_path / "venv_app"
    venv_repo.mkdir()
    bin_dir = venv_repo / ".venv" / ("Scripts" if sys.platform.startswith("win") else "bin")
    bin_dir.mkdir(parents=True)
    exe = bin_dir / ("pytest.exe" if sys.platform.startswith("win") else "pytest")
    exe.write_text("", encoding="utf-8")
    monkeypatch.setattr("aiorch.state.tier0.shutil.which", lambda _name: None)
    assert detect_checks(venv_repo, Stack.PYTHON)["tests"] == [str(exe)]

    # pnpm JS repo with package.json scripts
    pnpm_repo = tmp_path / "pnpm_app"
    pnpm_repo.mkdir()
    (pnpm_repo / "pnpm-lock.yaml").write_text("", encoding="utf-8")
    (pnpm_repo / "package.json").write_text(
        json.dumps({"scripts": {"lint": "eslint .", "test": "jest"}}), encoding="utf-8"
    )
    js_checks = detect_checks(pnpm_repo, Stack.TS_NEXT)
    assert js_checks["lint"] == ["pnpm", "run", "lint"]
    assert js_checks["tests"] == ["pnpm", "run", "test"]

    # Go & Rust fallback for generic stack
    go_repo = tmp_path / "go_app"
    go_repo.mkdir()
    (go_repo / "go.mod").write_text("module example\n", encoding="utf-8")
    assert detect_checks(go_repo, Stack.GENERIC)["tests"] == ["go", "test", "./..."]

    rs_repo = tmp_path / "rs_app"
    rs_repo.mkdir()
    (rs_repo / "Cargo.toml").write_text('[package]\nname = "x"\n', encoding="utf-8")
    assert detect_checks(rs_repo, Stack.GENERIC)["check"] == ["cargo", "check"]


def test_doctor_and_setup_cli_offline(git_repo: Path, monkeypatch) -> None:
    fake_report = MachineReport(
        os_name="Linux",
        arch="x86_64",
        python_version="3.12.0",
        total_ram_gb=16.0,
        gpus=[GpuInfo(vendor="NVIDIA", name="RTX Test", total_vram_gb=8.0, usable_vram_gb=8.0)],
        recommended_profile="6gb",
        tools={"git": True, "uv": True, "llmfit": False, "ollama": False},
        git_version="git version 2.44.0",
        package_manager="apt-get",
        proxy_installed=False,
        cloud_keys_present={"ANTHROPIC_API_KEY": False, "GEMINI_API_KEY": False},
        ollama=OllamaStatus(binary_found=False, base_url="http://localhost:11434", reachable=False),
        ides=[],
        install_commands={"ollama": "curl", "llmfit": "curl", "uv": "curl"},
    )
    monkeypatch.setattr("aiorch.cli.probe_machine", lambda root, **kw: fake_report)
    monkeypatch.setattr("aiorch.system.wizard.probe_machine", lambda root, **kw: fake_report)

    doc = runner.invoke(app, ["doctor", "--path", str(git_repo), "--no-ollama", "--json"])
    assert doc.exit_code == 0, doc.output
    parsed = json.loads(doc.output)
    assert parsed["healthy"] is True and parsed["machine"]["recommended_profile"] == "6gb"

    dry = runner.invoke(app, ["setup", "--path", str(git_repo), "--yes", "--no-ollama", "--dry-run"])
    assert dry.exit_code == 0, dry.output
    assert not (git_repo / ".ai-context").exists()

    applied = runner.invoke(app, ["setup", "--path", str(git_repo), "--yes", "--no-ollama"])
    assert applied.exit_code == 0, applied.output
    assert (git_repo / ".ai-context" / "HANDOFF.md").is_file()
    assert load_global_config().default_profile == "6gb"


def test_wire_ide_mcp_handles_utf8_bom(tmp_path: Path) -> None:
    cfg = tmp_path / ".vscode" / "mcp.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_bytes(b"\xef\xbb\xbf" + json.dumps({"servers": {"keep": {"command": "echo"}}}).encode("utf-8"))

    res = wire_ide_mcp("vscode", tmp_path, config_path=cfg, dry_run=False)
    assert res["backup"] is not None
    merged = json.loads(cfg.read_text(encoding="utf-8"))
    assert "keep" in merged["servers"] and "ai-wrap" in merged["servers"]


def test_setup_non_tty_dry_run_without_yes_and_no_use_llmfit(git_repo: Path, monkeypatch) -> None:
    fake_report = MachineReport(
        os_name="Linux",
        arch="x86_64",
        python_version="3.12.0",
        total_ram_gb=16.0,
        gpus=[],
        recommended_profile="cpu",
        tools={"git": True, "uv": True, "llmfit": True, "ollama": False},
        git_version="git version 2.44.0",
        package_manager="apt-get",
        proxy_installed=False,
        cloud_keys_present={"ANTHROPIC_API_KEY": False, "GEMINI_API_KEY": False},
        ollama=OllamaStatus(binary_found=False, base_url="http://localhost:11434", reachable=False),
        ides=[],
        install_commands={"ollama": "curl", "llmfit": "curl", "uv": "curl"},
    )
    monkeypatch.setattr("aiorch.cli.probe_machine", lambda root, **kw: fake_report)
    monkeypatch.setattr("aiorch.system.wizard.probe_machine", lambda root, **kw: fake_report)

    dry_no_yes = runner.invoke(app, ["setup", "--path", str(git_repo), "--dry-run", "--skip-ide"])
    assert dry_no_yes.exit_code == 0, dry_no_yes.output
    assert not (git_repo / ".ai-context").exists()

    no_llm = runner.invoke(app, ["setup", "--path", str(git_repo), "--yes", "--no-use-llmfit", "--dry-run"])
    assert no_llm.exit_code == 0, no_llm.output


def test_wire_ide_mcp_scopes_path_for_workspace_vs_global(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    ws_cfg = repo / ".vscode" / "mcp.json"
    agy_cfg = tmp_path / ".gemini" / "config" / "mcp_config.json"
    claude_cfg = tmp_path / ".claude.json"

    wire_ide_mcp("vscode", repo, config_path=ws_cfg)
    wire_ide_mcp("antigravity", repo, config_path=agy_cfg)
    wire_ide_mcp("claude_code", repo, config_path=claude_cfg)

    ws_entry = json.loads(ws_cfg.read_text(encoding="utf-8"))["servers"]["ai-wrap"]
    agy_entry = json.loads(agy_cfg.read_text(encoding="utf-8"))["mcpServers"]["ai-wrap"]
    claude_entry = json.loads(claude_cfg.read_text(encoding="utf-8"))["mcpServers"]["ai-wrap"]

    assert "--path" in ws_entry["args"] and ws_entry["type"] == "stdio"
    assert "--path" not in agy_entry["args"] and "type" not in agy_entry
    assert "--path" not in claude_entry["args"]
