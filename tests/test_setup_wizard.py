from __future__ import annotations

import json
import sys
from pathlib import Path

from typer.testing import CliRunner

from aiorch.cli import app
from aiorch.config import GlobalConfig, LocalRuntimeConfig, load_global_config, save_profile_selection
from aiorch.state.schema import Stack
from aiorch.state.tier0 import detect_checks
from aiorch.system.ide_wire import wire_ide_mcp
from aiorch.system.probe import GpuInfo, MachineReport, OllamaStatus
from aiorch.system.wizard import build_doctor_checks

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
    # The fake report says llmfit is installed; never run a real llmfit from the developer's PATH.
    monkeypatch.setattr("aiorch.system.recommender.query_llmfit", lambda *_args, **_kwargs: [])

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


def test_doctor_checks_zero_network_runtime_and_auth_warnings(tmp_path: Path, monkeypatch) -> None:
    import socket

    def no_network(*_args, **_kwargs):
        raise AssertionError("build_doctor_checks() must never hit the network")

    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(socket.socket, "connect", no_network)

    def make_report(*, ollama_err: str = "", binary: bool = False, local_runtime: dict | None = None) -> MachineReport:
        return MachineReport(
            os_name="Linux",
            arch="x86_64",
            python_version="3.12.0",
            total_ram_gb=16.0,
            gpus=[],
            recommended_profile="cpu",
            tools={"git": True, "uv": True, "llmfit": False, "ollama": binary},
            git_version="git version 2.44.0",
            package_manager="apt-get",
            proxy_installed=False,
            cloud_keys_present={"ANTHROPIC_API_KEY": False, "GEMINI_API_KEY": False},
            ollama=OllamaStatus(
                binary_found=binary, base_url="http://localhost:11434", reachable=False, error=ollama_err
            ),
            ides=[],
            install_commands={"ollama": "curl", "llmfit": "curl", "uv": "curl"},
            local_runtime=local_runtime,
        )

    # 1. backend="none" (standalone, split skipped, split unreachable, split ready)
    checks_none, _ = build_doctor_checks(
        tmp_path,
        make_report(local_runtime={"reachable": False}),
        GlobalConfig(local_runtime=LocalRuntimeConfig(backend="none", embed_backend="disabled")),
    )
    by_name = {c["name"]: c for c in checks_none}
    assert by_name["Local LLM Runtime"]["status"] == "PASS"
    assert "Deterministic-only" in by_name["Local LLM Runtime"]["detail"]

    cfg_none_split = GlobalConfig(
        local_runtime=LocalRuntimeConfig(
            backend="none", embed_backend="ollama", embed_base_url="http://127.0.0.1:11434"
        )
    )
    assert (
        dict(
            (c["name"], c)
            for c in build_doctor_checks(tmp_path, make_report(ollama_err="skipped", local_runtime={}), cfg_none_split)[
                0
            ]
        )["Local LLM Runtime"]["status"]
        == "PASS"
    )
    assert (
        dict(
            (c["name"], c)
            for c in build_doctor_checks(
                tmp_path, make_report(local_runtime={"embed_reachable": False, "embed_error": "down"}), cfg_none_split
            )[0]
        )["Local LLM Runtime"]["status"]
        == "WARN"
    )
    assert (
        dict(
            (c["name"], c)
            for c in build_doctor_checks(
                tmp_path, make_report(local_runtime={"embed_reachable": True}), cfg_none_split
            )[0]
        )["Local LLM Runtime"]["status"]
        == "PASS"
    )

    # 2. backend="openai_compat" (skipped, offline, reachable without ollama binary, split embed offline)
    cfg_oai_loop = GlobalConfig(
        local_runtime=LocalRuntimeConfig(
            backend="openai_compat", base_url="http://127.0.0.1:8080", api_key_env="LOCAL_KEY"
        )
    )
    c_skip = dict(
        (c["name"], c)
        for c in build_doctor_checks(
            tmp_path, make_report(ollama_err="skipped", local_runtime={"reachable": False, "error": None}), cfg_oai_loop
        )[0]
    )
    assert c_skip["Local LLM Runtime"]["status"] == "PASS"
    assert "Runtime Auth Transport" not in c_skip  # loopback http:// is allowed without auth warning

    c_down = dict(
        (c["name"], c)
        for c in build_doctor_checks(
            tmp_path, make_report(local_runtime={"reachable": False, "error": "refused"}), cfg_oai_loop
        )[0]
    )
    assert c_down["Local LLM Runtime"]["status"] == "WARN"

    c_ok = dict(
        (c["name"], c)
        for c in build_doctor_checks(
            tmp_path,
            make_report(local_runtime={"reachable": True, "installed": ["qwen.gguf"], "embed_reachable": True}),
            cfg_oai_loop,
        )[0]
    )
    assert c_ok["Local LLM Runtime"]["status"] == "PASS" and "qwen.gguf" in c_ok["Local LLM Runtime"]["detail"]

    c_emb_bad = dict(
        (c["name"], c)
        for c in build_doctor_checks(
            tmp_path,
            make_report(local_runtime={"reachable": True, "embed_reachable": False, "embed_error": "timeout"}),
            cfg_oai_loop,
        )[0]
    )
    assert c_emb_bad["Local LLM Runtime"]["status"] == "WARN"

    # 3. Non-loopback http:// + api_key_env emits Runtime Auth Transport WARN; ollama + bad split embed warns
    cfg_remote_http = GlobalConfig(
        local_runtime=LocalRuntimeConfig(
            backend="openai_compat", base_url="http://10.0.0.5:8080", api_key_env="REMOTE_KEY"
        )
    )
    c_remote = dict(
        (c["name"], c)
        for c in build_doctor_checks(
            tmp_path, make_report(local_runtime={"reachable": True, "installed": ["x.gguf"]}), cfg_remote_http
        )[0]
    )
    assert c_remote["Runtime Auth Transport"]["status"] == "WARN"

    c_ol_split = dict(
        (c["name"], c)
        for c in build_doctor_checks(
            tmp_path,
            make_report(
                ollama_err="skipped",
                binary=True,
                local_runtime={
                    "embed_reachable": False,
                    "embed_error": "down",
                    "embed_base_url": "http://127.0.0.1:8081",
                },
            ),
            GlobalConfig(),
        )[0]
    )
    assert c_ol_split["Ollama (local LLM)"]["status"] == "WARN"
    assert "split embed unreachable" in c_ol_split["Ollama (local LLM)"]["detail"]


def test_doctor_checks_antigravity_plugin_version_sync(tmp_path: Path) -> None:
    from aiorch import __version__
    from aiorch.system.probe import DetectedIde

    cfg_path = tmp_path / ".gemini" / "config" / "mcp_config.json"
    plugin_json = tmp_path / ".gemini" / "config" / "plugins" / "ai-wrap" / "plugin.json"

    def make_agy_report(detected: bool) -> MachineReport:
        return MachineReport(
            os_name="Linux",
            arch="x86_64",
            python_version="3.12.0",
            total_ram_gb=16.0,
            gpus=[],
            recommended_profile="cpu",
            tools={"git": True, "uv": True, "llmfit": False, "ollama": False},
            git_version="git version 2.44.0",
            package_manager="apt-get",
            proxy_installed=False,
            cloud_keys_present={"ANTHROPIC_API_KEY": False, "GEMINI_API_KEY": False},
            ollama=OllamaStatus(
                binary_found=False, base_url="http://localhost:11434", reachable=False, error="skipped"
            ),
            ides=[
                DetectedIde(
                    id="antigravity", name="Antigravity", config_path=str(cfg_path), detected=detected, reason="test"
                )
            ],
            install_commands={"ollama": "curl", "llmfit": "curl", "uv": "curl"},
        )

    absent = dict((c["name"], c) for c in build_doctor_checks(tmp_path, make_agy_report(False), GlobalConfig())[0])
    assert "Antigravity Plugin" not in absent

    missing = dict((c["name"], c) for c in build_doctor_checks(tmp_path, make_agy_report(True), GlobalConfig())[0])
    assert missing["Antigravity Plugin"]["status"] == "WARN"
    assert "Not installed" in missing["Antigravity Plugin"]["detail"]

    plugin_json.parent.mkdir(parents=True)
    plugin_json.write_text(json.dumps({"version": "0.8.1"}), encoding="utf-8")
    stale = dict((c["name"], c) for c in build_doctor_checks(tmp_path, make_agy_report(True), GlobalConfig())[0])
    assert stale["Antigravity Plugin"]["status"] == "WARN"
    assert "0.8.1" in stale["Antigravity Plugin"]["detail"] and __version__ in stale["Antigravity Plugin"]["detail"]

    plugin_json.write_text(json.dumps({"version": __version__}), encoding="utf-8")
    synced = dict((c["name"], c) for c in build_doctor_checks(tmp_path, make_agy_report(True), GlobalConfig())[0])
    assert synced["Antigravity Plugin"]["status"] == "PASS"
    assert __version__ in synced["Antigravity Plugin"]["detail"]


def test_setup_non_git_dir_guards_workspace_prompts_and_writes(tmp_path: Path, monkeypatch) -> None:
    from rich.console import Console

    from aiorch.system.probe import DetectedIde
    from aiorch.system.wizard import _bootstrap_repo_step, _wire_detected_ides

    non_repo = tmp_path / "system32_like"
    non_repo.mkdir()
    ws_cfg = non_repo / ".vscode" / "mcp.json"
    agy_cfg = tmp_path / ".gemini" / "config" / "mcp_config.json"

    fake_report = MachineReport(
        os_name="Windows",
        arch="AMD64",
        python_version="3.12.0",
        total_ram_gb=16.0,
        gpus=[],
        recommended_profile="cpu",
        tools={"git": True, "uv": True, "llmfit": False, "ollama": False},
        git_version="git version 2.44.0",
        package_manager="winget",
        proxy_installed=False,
        cloud_keys_present={"ANTHROPIC_API_KEY": False, "GEMINI_API_KEY": False},
        ollama=OllamaStatus(binary_found=False, base_url="http://localhost:11434", reachable=False),
        ides=[
            DetectedIde(id="vscode", name="VS Code (workspace)", config_path=str(ws_cfg), detected=True, reason="test"),
            DetectedIde(id="antigravity", name="Antigravity", config_path=str(agy_cfg), detected=True, reason="test"),
        ],
        install_commands={"ollama": "winget", "llmfit": "winget", "uv": "ps"},
    )

    seen_prompts: list[tuple[str, bool]] = []

    def fake_confirm(text: str, *, default: bool = False) -> bool:
        seen_prompts.append((text, default))
        return False

    monkeypatch.setattr("aiorch.system.wizard.typer.confirm", fake_confirm)
    con = Console(quiet=True)
    assert _bootstrap_repo_step(con, non_repo, interactive=True, dry_run=False) is False
    _wire_detected_ides(con, non_repo, fake_report, interactive=True, write_ide=False, dry_run=False)

    init_prompts = [p for p in seen_prompts if "Initialize .ai-context/" in p[0]]
    vscode_prompts = [p for p in seen_prompts if "VS Code" in p[0]]
    assert len(init_prompts) == 1 and init_prompts[0][1] is False and "not a git" in init_prompts[0][0]
    assert len(vscode_prompts) == 1 and vscode_prompts[0][1] is False and "not a git" in vscode_prompts[0][0]

    # Non-interactive `setup --yes --write-ide` in a non-git dir skips workspace writes, keeps global IDEs
    monkeypatch.setattr("aiorch.cli.probe_machine", lambda root, **kw: fake_report)
    monkeypatch.setattr("aiorch.system.wizard.probe_machine", lambda root, **kw: fake_report)
    res = runner.invoke(app, ["setup", "--path", str(non_repo), "--yes", "--no-ollama", "--write-ide"])
    assert res.exit_code == 0, res.output
    assert not (non_repo / ".ai-context").exists()
    assert not ws_cfg.exists()
    assert agy_cfg.is_file()


def test_setup_wires_cursor_and_codex_hooks_and_remove_hooks_cleans_all(tmp_path: Path, monkeypatch) -> None:
    from rich.console import Console

    from aiorch.system.probe import DetectedIde
    from aiorch.system.wizard import _wire_detected_ides

    repo = tmp_path / "repo"
    repo.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    cursor_mcp = home / ".cursor" / "mcp.json"
    cursor_hooks = home / ".cursor" / "hooks.json"
    codex_hooks = home / ".codex" / "hooks.json"

    report = MachineReport(
        os_name="Linux",
        arch="x86_64",
        python_version="3.12.0",
        total_ram_gb=16.0,
        gpus=[],
        recommended_profile="cpu",
        tools={"git": True, "uv": True, "llmfit": False, "ollama": False},
        git_version="git version 2.44.0",
        package_manager="apt-get",
        proxy_installed=False,
        cloud_keys_present={"ANTHROPIC_API_KEY": False, "GEMINI_API_KEY": False},
        ollama=OllamaStatus(binary_found=False, base_url="http://localhost:11434", reachable=False),
        ides=[
            DetectedIde(id="cursor", name="Cursor", config_path=str(cursor_mcp), detected=True, reason="test"),
            DetectedIde(id="codex", name="Codex CLI", config_path=str(codex_hooks), detected=True, reason="test"),
        ],
        install_commands={"ollama": "curl", "llmfit": "curl", "uv": "curl"},
    )

    prompts: list[str] = []

    def confirm_yes(text: str, *, default: bool = False) -> bool:
        del default
        prompts.append(text)
        return True

    monkeypatch.setattr("aiorch.system.wizard.typer.confirm", confirm_yes)
    con = Console(quiet=True)
    wired = _wire_detected_ides(con, repo, report, interactive=True, write_ide=False, dry_run=False)
    assert {item["ide"] for item in wired} == {"cursor", "cursor_hooks", "codex_hooks"}
    assert not any("Configure ai-wrap MCP for Codex" in p for p in prompts)
    assert cursor_mcp.is_file() and cursor_hooks.is_file() and codex_hooks.is_file()

    # Non-interactive --yes --write-ide wires Cursor MCP+hooks and Codex hooks-only
    cursor_mcp.unlink()
    cursor_hooks.unlink()
    codex_hooks.unlink()
    wired_auto = _wire_detected_ides(con, repo, report, interactive=False, write_ide=True, dry_run=False)
    assert {item["ide"] for item in wired_auto} == {"cursor", "cursor_hooks", "codex_hooks"}
    assert cursor_mcp.is_file() and cursor_hooks.is_file() and codex_hooks.is_file()

    # `setup --remove-hooks` removes Cursor and Codex hooks alongside Antigravity/Claude
    monkeypatch.setattr(Path, "home", classmethod(lambda _cls: home))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    rem = runner.invoke(app, ["setup", "--remove-hooks"])
    assert rem.exit_code == 0, rem.output
    assert json.loads(cursor_hooks.read_text(encoding="utf-8")) == {"version": 1}
    assert json.loads(codex_hooks.read_text(encoding="utf-8")) == {}


def test_wire_antigravity_and_claude_shell_guard_pre_tool_use(tmp_path: Path) -> None:
    from aiorch.system.ide_wire import resolve_hook_command, wire_antigravity_plugin, wire_claude_hooks

    plugins_root = tmp_path / "plugins"
    wire_antigravity_plugin(plugins_root, include_mcp=False, shell_guard=False)
    agy_hooks_path = plugins_root / "ai-wrap" / "hooks.json"
    agy_off = json.loads(agy_hooks_path.read_text(encoding="utf-8"))["ai-wrap-handoff"]
    assert set(agy_off) == {"SessionStart", "Stop"}

    wire_antigravity_plugin(plugins_root, include_mcp=False, shell_guard=True)
    agy_on = json.loads(agy_hooks_path.read_text(encoding="utf-8"))["ai-wrap-handoff"]
    assert set(agy_on) == {"SessionStart", "Stop", "PreToolUse"}
    assert agy_on["PreToolUse"] == [
        {
            "matcher": "run_command",
            "hooks": [
                {
                    "type": "command",
                    "command": resolve_hook_command("pre-tool", fmt="antigravity"),
                    "timeout": 5,
                }
            ],
        }
    ]

    wire_antigravity_plugin(plugins_root, include_mcp=False, shell_guard=False)
    agy_reverted = json.loads(agy_hooks_path.read_text(encoding="utf-8"))["ai-wrap-handoff"]
    assert set(agy_reverted) == {"SessionStart", "Stop"}

    claude_settings = tmp_path / ".claude" / "settings.json"
    claude_settings.parent.mkdir(parents=True)
    user_pre_tool = {"matcher": "Write", "hooks": [{"type": "command", "command": "echo user-write-guard"}]}
    user_session = {"hooks": [{"type": "command", "command": "echo user-session"}]}
    claude_settings.write_text(
        json.dumps({"hooks": {"SessionStart": [user_session], "PreToolUse": [user_pre_tool]}}),
        encoding="utf-8",
    )

    wire_claude_hooks(claude_settings, shell_guard=False)
    c_off = json.loads(claude_settings.read_text(encoding="utf-8"))["hooks"]
    assert c_off["PreToolUse"] == [user_pre_tool]
    assert len(c_off["SessionStart"]) == 2 and len(c_off["Stop"]) == 1

    wire_claude_hooks(claude_settings, shell_guard=True)
    wire_claude_hooks(claude_settings, shell_guard=True)
    c_on = json.loads(claude_settings.read_text(encoding="utf-8"))["hooks"]
    assert len(c_on["PreToolUse"]) == 2
    assert c_on["PreToolUse"][0] == user_pre_tool
    assert c_on["PreToolUse"][1] == {
        "matcher": "Bash",
        "hooks": [
            {
                "type": "command",
                "command": resolve_hook_command("pre-tool", fmt="claude"),
                "timeout": 5,
            }
        ],
    }

    wire_claude_hooks(claude_settings, shell_guard=False)
    c_toggled_off = json.loads(claude_settings.read_text(encoding="utf-8"))["hooks"]
    assert c_toggled_off["PreToolUse"] == [user_pre_tool]
    assert len(c_toggled_off["SessionStart"]) == 2 and len(c_toggled_off["Stop"]) == 1

    wire_claude_hooks(claude_settings, shell_guard=True, remove=True)
    c_removed = json.loads(claude_settings.read_text(encoding="utf-8"))["hooks"]
    assert c_removed["PreToolUse"] == [user_pre_tool]
    assert c_removed["SessionStart"] == [user_session]
    assert "Stop" not in c_removed


def test_setup_shell_guard_standalone_and_upgrade_preservation(git_repo: Path, tmp_path: Path, monkeypatch) -> None:
    from aiorch.state.ide_sync import sync_ide_shims
    from aiorch.state.store import init_context
    from aiorch.system.ide_wire import resolve_hook_command, wire_antigravity_plugin, wire_claude_hooks
    from aiorch.system.probe import DetectedIde

    home = tmp_path / "home"
    (home / ".gemini" / "config").mkdir(parents=True)
    (home / ".claude").mkdir(parents=True)
    user_pre_tool = {"matcher": "Edit", "hooks": [{"type": "command", "command": "echo keep-edit-hook"}]}
    claude_settings = home / ".claude" / "settings.json"
    claude_settings.write_text(json.dumps({"hooks": {"PreToolUse": [user_pre_tool]}}), encoding="utf-8")
    wire_claude_hooks(claude_settings)
    wire_antigravity_plugin(home / ".gemini" / "config" / "plugins")
    monkeypatch.setattr(Path, "home", classmethod(lambda _cls: home))

    def fail_probe(*_args, **_kwargs):
        raise AssertionError("standalone --shell-guard must not probe machine or Ollama")

    monkeypatch.setattr("aiorch.cli.probe_machine", fail_probe)
    monkeypatch.setattr("aiorch.system.wizard.probe_machine", fail_probe)

    agy_hooks = home / ".gemini" / "config" / "plugins" / "ai-wrap" / "hooks.json"
    agy_before, claude_before = agy_hooks.read_bytes(), claude_settings.read_bytes()
    dry = runner.invoke(app, ["setup", "--shell-guard", "--dry-run"])
    assert dry.exit_code == 0, dry.output
    assert load_global_config().setup.shell_guard is False
    assert agy_hooks.read_bytes() == agy_before and claude_settings.read_bytes() == claude_before

    enabled = runner.invoke(app, ["setup", "--shell-guard"])
    assert enabled.exit_code == 0, enabled.output
    assert load_global_config().setup.shell_guard is True
    assert not (git_repo / ".ai-context").exists()
    agy_data = json.loads(agy_hooks.read_text(encoding="utf-8"))["ai-wrap-handoff"]
    assert "PreToolUse" in agy_data
    claude_data = json.loads(claude_settings.read_text(encoding="utf-8"))["hooks"]
    assert user_pre_tool in claude_data["PreToolUse"]
    assert any(
        h.get("hooks", [{}])[0].get("command") == resolve_hook_command("pre-tool", fmt="claude")
        for h in claude_data["PreToolUse"]
    )

    # Full `setup --yes --no-ollama --write-ide` upgrade preserves previously enabled shell_guard
    fake_report = MachineReport(
        os_name="Linux",
        arch="x86_64",
        python_version="3.12.0",
        total_ram_gb=16.0,
        gpus=[],
        recommended_profile="cpu",
        tools={"git": True, "uv": True, "llmfit": False, "ollama": False},
        git_version="git version 2.44.0",
        package_manager="apt-get",
        proxy_installed=False,
        cloud_keys_present={"ANTHROPIC_API_KEY": False, "GEMINI_API_KEY": False},
        ollama=OllamaStatus(binary_found=False, base_url="http://localhost:11434", reachable=False),
        ides=[
            DetectedIde(
                id="antigravity",
                name="Antigravity",
                config_path=str(home / ".gemini" / "config" / "mcp_config.json"),
                detected=True,
                reason="test",
            ),
            DetectedIde(
                id="claude_code",
                name="Claude Code",
                config_path=str(home / ".claude.json"),
                detected=True,
                reason="test",
            ),
        ],
        install_commands={"ollama": "curl", "llmfit": "curl", "uv": "curl"},
    )
    monkeypatch.setattr("aiorch.cli.probe_machine", lambda root, **kw: fake_report)
    monkeypatch.setattr("aiorch.system.wizard.probe_machine", lambda root, **kw: fake_report)

    upgraded = runner.invoke(app, ["setup", "--path", str(git_repo), "--yes", "--no-ollama", "--write-ide"])
    assert upgraded.exit_code == 0, upgraded.output
    assert load_global_config().setup.shell_guard is True
    assert "PreToolUse" in json.loads(agy_hooks.read_text(encoding="utf-8"))["ai-wrap-handoff"]
    claude_after_upgrade = json.loads(claude_settings.read_text(encoding="utf-8"))["hooks"]
    assert len(claude_after_upgrade["PreToolUse"]) == 2

    # Standalone `--no-shell-guard` strips ai-wrap PreToolUse while keeping SessionStart/Stop and user hooks
    monkeypatch.setattr("aiorch.cli.probe_machine", fail_probe)
    monkeypatch.setattr("aiorch.system.wizard.probe_machine", fail_probe)
    disabled = runner.invoke(app, ["setup", "--no-shell-guard"])
    assert disabled.exit_code == 0, disabled.output
    assert load_global_config().setup.shell_guard is False
    agy_after_disable = json.loads(agy_hooks.read_text(encoding="utf-8"))["ai-wrap-handoff"]
    assert set(agy_after_disable) == {"SessionStart", "Stop"}
    claude_after_disable = json.loads(claude_settings.read_text(encoding="utf-8"))["hooks"]
    assert claude_after_disable["PreToolUse"] == [user_pre_tool]
    assert len(claude_after_disable["SessionStart"]) == 1 and len(claude_after_disable["Stop"]) == 1

    # Generated IDE shim mentions `ai-wrap run -- <cmd>` alongside `ai-wrap check`
    init_context(git_repo)
    sync_ide_shims(git_repo, targets=["claude"])
    shim_text = (git_repo / ".claude" / "CLAUDE.local.md").read_text(encoding="utf-8")
    assert "ai-wrap check <name>" in shim_text and "ai-wrap run -- <cmd>" in shim_text


def test_setup_refresh_ide_preserves_custom_models_and_shell_guard(tmp_path: Path, git_repo: Path, monkeypatch) -> None:
    from aiorch import __version__
    from aiorch.config import load_global_config, save_profile_selection, set_shell_guard, write_global_config
    from aiorch.system.probe import DetectedIde

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("AI_WRAP_HOME", str(home / ".ai-wrap"))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))

    write_global_config()
    save_profile_selection(
        "6gb",
        router="qwen2.5-coder:3b",
        coder="qwen2.5-coder:3b",
        embed_model="mxbai-embed-large",
    )
    set_shell_guard(True)

    agy_cfg = home / ".gemini" / "config" / "mcp_config.json"
    agy_plugin = home / ".gemini" / "config" / "plugins" / "ai-wrap" / "plugin.json"
    agy_plugin.parent.mkdir(parents=True)
    agy_plugin.write_text(json.dumps({"version": "1.3.0"}), encoding="utf-8")

    fake_report = MachineReport(
        os_name="Windows",
        arch="AMD64",
        python_version="3.12.0",
        total_ram_gb=16.0,
        gpus=[],
        recommended_profile="6gb",
        tools={"git": True, "uv": True, "llmfit": False, "ollama": True},
        git_version="git version 2.44.0",
        package_manager="winget",
        proxy_installed=False,
        cloud_keys_present={"ANTHROPIC_API_KEY": False, "GEMINI_API_KEY": False},
        ollama=OllamaStatus(
            binary_found=True,
            base_url="http://localhost:11434",
            reachable=True,
            models=["llama3.2:latest", "nomic-embed-text:latest", "qwen2.5-coder:3b", "mxbai-embed-large"],
        ),
        ides=[
            DetectedIde(id="antigravity", name="Antigravity", config_path=str(agy_cfg), detected=True, reason="test")
        ],
        install_commands={"ollama": "winget", "llmfit": "winget", "uv": "ps"},
    )
    monkeypatch.setattr("aiorch.cli.probe_machine", lambda root, **kw: fake_report)
    monkeypatch.setattr("aiorch.system.wizard.probe_machine", lambda root, **kw: fake_report)
    monkeypatch.setattr(
        "aiorch.system.wizard.recommend_models",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should not re-recommend models")),
    )

    drift = dict((c["name"], c) for c in build_doctor_checks(git_repo, fake_report, load_global_config())[0])
    assert drift["Antigravity Plugin"]["status"] == "WARN"
    assert "ai-wrap setup --refresh-ide" in drift["Antigravity Plugin"]["fix"]

    runner = CliRunner()
    dry = runner.invoke(app, ["setup", "--path", str(git_repo), "--refresh-ide", "--dry-run"])
    assert dry.exit_code == 0, dry.output
    assert json.loads(agy_plugin.read_text(encoding="utf-8"))["version"] == "1.3.0"

    refreshed = runner.invoke(app, ["setup", "--path", str(git_repo), "--refresh-ide"])
    assert refreshed.exit_code == 0, refreshed.output
    after_cfg = load_global_config()
    assert after_cfg.profiles["6gb"].router == "qwen2.5-coder:3b"
    assert after_cfg.profiles["6gb"].embed_model == "mxbai-embed-large"
    assert after_cfg.setup.shell_guard is True
    assert json.loads(agy_plugin.read_text(encoding="utf-8"))["version"] == __version__
    agy_hooks = json.loads((agy_plugin.parent / "hooks.json").read_text(encoding="utf-8"))["ai-wrap-handoff"]
    assert "PreToolUse" in agy_hooks
