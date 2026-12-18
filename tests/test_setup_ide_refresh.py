"""Setup flows that edit IDE configs: refresh scope, the shell-guard toggle and unreadable configs (CliRunner)."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from rich.console import Console
from typer.testing import CliRunner

from aiorch.cli import app
from aiorch.config import GlobalConfig, global_config_path, load_global_config
from aiorch.system.ide_wire import (
    build_mcp_entry,
    resolve_hook_command,
    wire_antigravity_plugin,
    wire_claude_hooks,
    wire_cursor_hooks,
)
from aiorch.system.probe import DetectedIde, MachineReport, OllamaStatus, probe_machine
from aiorch.system.wizard import _print_skipped, build_doctor_checks

runner = CliRunner()

LEGACY_FALLBACK = '"C:\\Program Files\\Python312\\python.exe" -m aiorch.hooks session-start --format claude'
POSIX_FALLBACK = "/usr/bin/python3 -m aiorch.hooks stop"
OTHER_TOOL = "othertool hook-event stop"
USER_HANDLER = {"type": "command", "command": "my-own-startup-script.sh"}
ORIGINAL_BAK = b'{"original": true}\n'


def _report(ides: list[DetectedIde], *, reachable: bool = False) -> MachineReport:
    return MachineReport(
        os_name="Linux",
        arch="x86_64",
        python_version="3.12.0",
        total_ram_gb=16.0,
        gpus=[],
        recommended_profile="cpu",
        tools={"git": True, "uv": True, "llmfit": False, "ollama": reachable},
        git_version="git version 2.44.0",
        package_manager="apt-get",
        proxy_installed=False,
        cloud_keys_present={"ANTHROPIC_API_KEY": False, "GEMINI_API_KEY": False},
        ollama=OllamaStatus(
            binary_found=reachable,
            base_url="http://localhost:11434",
            reachable=reachable,
            version="0.5.0" if reachable else None,
        ),
        ides=ides,
        install_commands={"ollama": "curl", "llmfit": "curl", "uv": "curl"},
    )


def _ide(ide_id: str, name: str, config_path: Path) -> DetectedIde:
    return DetectedIde(id=ide_id, name=name, config_path=str(config_path), detected=True, reason="test")


def _patch_probe(monkeypatch: pytest.MonkeyPatch, report: MachineReport) -> None:
    monkeypatch.setattr("aiorch.cli.probe_machine", lambda root, **kw: report)
    monkeypatch.setattr("aiorch.system.wizard.probe_machine", lambda root, **kw: report)


def _forbid_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_args, **_kwargs):
        raise AssertionError("this command must not probe the machine")

    monkeypatch.setattr("aiorch.cli.probe_machine", fail)
    monkeypatch.setattr("aiorch.system.wizard.probe_machine", fail)


def _snapshot(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def _flat(text: str) -> str:
    return " ".join(text.split())


def _squash(text: str) -> str:
    return "".join(text.split())


def _write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _is_ours(command: object) -> bool:
    if not isinstance(command, str) or not command.strip():
        return False
    first = command.strip().split()[0].strip('"').replace("\\", "/").rsplit("/", 1)[-1].lower()
    if first in ("ai-wrap", "ai-wrap.exe"):
        return " hook-event" in command
    return "-m aiorch.hooks" in command


def _claude_commands(data: dict, event: str) -> list[str]:
    return [h.get("command", "") for g in data.get("hooks", {}).get(event, []) for h in g.get("hooks", [])]


def _handler(command: str, timeout: int = 10) -> dict:
    return {"type": "command", "command": command, "timeout": timeout}


def _seed_v1_4_3_home(home: Path) -> dict[str, Path]:
    """IDE configs as an earlier release wrote them, plus one handler each from the user and another tool."""
    paths = {
        "claude": home / ".claude" / "settings.json",
        "cursor_hooks": home / ".cursor" / "hooks.json",
        "cursor_mcp": home / ".cursor" / "mcp.json",
        "codex": home / ".codex" / "hooks.json",
    }
    _write_json(
        paths["claude"],
        {
            "hooks": {
                "SessionStart": [{"hooks": [_handler(LEGACY_FALLBACK), USER_HANDLER]}],
                "Stop": [
                    {"hooks": [_handler(POSIX_FALLBACK)]},
                    {"hooks": [{"type": "command", "command": OTHER_TOOL}]},
                ],
            }
        },
    )
    paths["claude"].with_name("settings.json.ai-wrap.bak").write_bytes(ORIGINAL_BAK)
    _write_json(
        paths["cursor_hooks"],
        {
            "version": 1,
            "hooks": {
                "sessionStart": [{"command": LEGACY_FALLBACK}, {"command": "echo mine"}],
                "stop": [{"command": POSIX_FALLBACK}],
            },
        },
    )
    _write_json(
        paths["cursor_mcp"], {"mcpServers": {"ai-wrap": {"command": "old", "args": []}, "mine": {"command": "x"}}}
    )
    _write_json(
        paths["codex"],
        {
            "hooks": {
                "SessionStart": [{"hooks": [_handler(LEGACY_FALLBACK)]}],
                "Stop": [{"hooks": [_handler(POSIX_FALLBACK)]}],
            }
        },
    )
    (home / ".gemini" / "config").mkdir(parents=True)
    return paths


def _four_ides(home: Path) -> list[DetectedIde]:
    return [
        _ide("antigravity", "Antigravity", home / ".gemini" / "config" / "mcp_config.json"),
        _ide("cursor", "Cursor", home / ".cursor" / "mcp.json"),
        _ide("claude_code", "Claude Code", home / ".claude.json"),
        _ide("codex", "Codex CLI", home / ".codex" / "hooks.json"),
    ]


def test_refresh_after_upgrade_keeps_user_and_other_handlers(
    git_repo: Path, user_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _seed_v1_4_3_home(user_home)
    _patch_probe(monkeypatch, _report(_four_ides(user_home)))
    before = _snapshot(user_home)

    dry = runner.invoke(app, ["setup", "--path", str(git_repo), "--refresh-ide", "--dry-run"])
    assert dry.exit_code == 0, dry.output
    assert _snapshot(user_home) == before
    assert _flat(dry.output).count("Would update") == 4

    refreshed = runner.invoke(app, ["setup", "--path", str(git_repo), "--refresh-ide"])
    assert refreshed.exit_code == 0, refreshed.output
    claude = _read_json(paths["claude"])
    assert [c for c in _claude_commands(claude, "SessionStart") if _is_ours(c)] == [
        resolve_hook_command("session-start", fmt="claude")
    ]
    assert USER_HANDLER["command"] in _claude_commands(claude, "SessionStart")
    assert OTHER_TOOL in _claude_commands(claude, "Stop")
    assert len([c for c in _claude_commands(claude, "Stop") if _is_ours(c)]) == 1
    assert paths["claude"].with_name("settings.json.ai-wrap.bak").read_bytes() == ORIGINAL_BAK
    cursor = _read_json(paths["cursor_hooks"])["hooks"]
    assert cursor["sessionStart"] == [
        {"command": resolve_hook_command("session-start", fmt="cursor")},
        {"command": "echo mine"},
    ]
    assert cursor["stop"] == [{"command": resolve_hook_command("stop", fmt="cursor")}]
    codex = _read_json(paths["codex"])
    assert len([c for c in _claude_commands(codex, "SessionStart") if _is_ours(c)]) == 1
    assert len([c for c in _claude_commands(codex, "Stop") if _is_ours(c)]) == 1
    mcp = _read_json(paths["cursor_mcp"])["mcpServers"]
    assert mcp["mine"] == {"command": "x"}
    assert mcp["ai-wrap"] == build_mcp_entry(git_repo, include_type=False, include_path=False)
    assert not (user_home / ".gemini" / "config" / "plugins").exists()

    after_first = _snapshot(user_home)
    again = runner.invoke(app, ["setup", "--path", str(git_repo), "--refresh-ide"])
    assert again.exit_code == 0, again.output
    assert _snapshot(user_home) == after_first


def test_refresh_leaves_never_wired_ides_alone(
    git_repo: Path, user_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (user_home / ".cursor").mkdir()
    (user_home / ".codex").mkdir()
    _patch_probe(
        monkeypatch,
        _report(
            [
                _ide("cursor", "Cursor", user_home / ".cursor" / "mcp.json"),
                _ide("codex", "Codex CLI", user_home / ".codex" / "hooks.json"),
            ]
        ),
    )
    result = runner.invoke(app, ["setup", "--path", str(git_repo), "--refresh-ide"])
    assert result.exit_code == 0, result.output
    assert not (user_home / ".cursor" / "mcp.json").exists()
    assert not (user_home / ".cursor" / "hooks.json").exists()
    assert not (user_home / ".codex" / "hooks.json").exists()
    flat = _flat(result.output)
    assert flat.count("Left alone (not wired by ai-wrap yet):") == 1
    hint = flat.split("Left alone (not wired by ai-wrap yet):", 1)[1].split("Run `ai-wrap setup`", 1)[0]
    assert "Cursor" in hint and "Codex CLI" in hint
    assert "Run `ai-wrap setup` to choose which IDEs to wire." in flat


def test_refresh_updates_only_parts_already_wired(
    git_repo: Path, user_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mcp = user_home / ".cursor" / "mcp.json"
    _write_json(mcp, {"mcpServers": {"ai-wrap": {"command": "old"}}})
    _patch_probe(monkeypatch, _report([_ide("cursor", "Cursor", mcp)]))
    result = runner.invoke(app, ["setup", "--path", str(git_repo), "--refresh-ide"])
    assert result.exit_code == 0, result.output
    assert _read_json(mcp)["mcpServers"]["ai-wrap"] == build_mcp_entry(git_repo, include_type=False, include_path=False)
    assert not (user_home / ".cursor" / "hooks.json").exists()


@pytest.mark.parametrize("flag", ["--shell-guard", "--no-shell-guard"])
def test_shell_guard_toggle_leaves_unwired_setup_alone(
    flag: str, user_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forbid_probe(monkeypatch)
    settings = user_home / ".claude" / "settings.json"
    _write_json(settings, {"model": "opus"})
    (user_home / ".gemini" / "config").mkdir(parents=True)
    before = _snapshot(user_home)
    result = runner.invoke(app, ["setup", flag])
    assert result.exit_code == 0, result.output
    assert _snapshot(user_home) == before
    assert not (user_home / ".gemini" / "config" / "plugins" / "ai-wrap").exists()
    enabled = flag == "--shell-guard"
    assert load_global_config().setup.shell_guard is enabled
    assert (
        f"Saved shell_guard = {enabled}. ai-wrap hooks are not installed in any IDE, so no IDE file changed; "
        "run `ai-wrap setup` to install them."
    ) in _flat(result.output)


def test_shell_guard_toggle_after_remove_hooks_adds_nothing(user_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _forbid_probe(monkeypatch)
    settings = user_home / ".claude" / "settings.json"
    plugins = user_home / ".gemini" / "config" / "plugins"
    wire_claude_hooks(settings)
    wire_antigravity_plugin(plugins)
    removed = runner.invoke(app, ["setup", "--remove-hooks"])
    assert removed.exit_code == 0, removed.output
    toggled = runner.invoke(app, ["setup", "--no-shell-guard"])
    assert toggled.exit_code == 0, toggled.output
    data = _read_json(settings) if settings.exists() else {}
    assert not any(_is_ours(c) for ev in ("SessionStart", "Stop", "PreToolUse") for c in _claude_commands(data, ev))
    assert not (plugins / "ai-wrap").exists()


def test_shell_guard_toggle_with_skip_ide_changes_only_config(user_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _forbid_probe(monkeypatch)
    wire_claude_hooks(user_home / ".claude" / "settings.json")
    wire_antigravity_plugin(user_home / ".gemini" / "config" / "plugins")
    before = _snapshot(user_home)
    result = runner.invoke(app, ["setup", "--shell-guard", "--skip-ide"])
    assert result.exit_code == 0, result.output
    assert load_global_config().setup.shell_guard is True
    assert _snapshot(user_home) == before
    assert "Saved shell_guard = True; IDE files left unchanged (--skip-ide)." in _flat(result.output)


def test_shell_guard_toggle_changes_only_pre_tool_handlers(user_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _forbid_probe(monkeypatch)
    settings = user_home / ".claude" / "settings.json"
    start = [{"hooks": [_handler(LEGACY_FALLBACK)]}]
    stop = [{"hooks": [_handler(POSIX_FALLBACK)]}]
    _write_json(settings, {"hooks": {"SessionStart": start, "Stop": stop}})
    result = runner.invoke(app, ["setup", "--shell-guard"])
    assert result.exit_code == 0, result.output
    hooks = _read_json(settings)["hooks"]
    assert hooks["SessionStart"] == start and hooks["Stop"] == stop
    assert [c for c in _claude_commands({"hooks": hooks}, "PreToolUse") if _is_ours(c)] == [
        resolve_hook_command("pre-tool", fmt="claude")
    ]


# --- unreadable configs ------------------------------------------------------------------------------------------


def test_setup_continues_past_unreadable_ide_mcp_config(
    git_repo: Path, user_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cursor_mcp = user_home / ".cursor" / "mcp.json"
    cursor_mcp.parent.mkdir()
    jsonc = b'{\n  // my servers\n  "mcpServers": {},\n}\n'
    cursor_mcp.write_bytes(jsonc)
    (user_home / ".codex").mkdir()
    _patch_probe(
        monkeypatch,
        _report(
            [
                _ide("cursor", "Cursor", cursor_mcp),
                _ide("codex", "Codex CLI", user_home / ".codex" / "hooks.json"),
            ]
        ),
    )
    result = runner.invoke(app, ["setup", "--path", str(git_repo), "--yes", "--no-ollama", "--write-ide"])
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(result.exception)
    assert cursor_mcp.read_bytes() == jsonc
    codex = _read_json(user_home / ".codex" / "hooks.json")
    assert any(_is_ours(c) for c in _claude_commands(codex, "SessionStart"))
    assert _flat(result.output).count("Skipped Cursor:") == 1


def test_remove_hooks_continues_past_unreadable_config(user_home: Path) -> None:
    claude = user_home / ".claude" / "settings.json"
    claude.parent.mkdir()
    jsonc = b'{\n  // mine\n  "model": "x",\n}\n'
    claude.write_bytes(jsonc)
    cursor = user_home / ".cursor" / "hooks.json"
    wire_cursor_hooks(cursor)
    result = runner.invoke(app, ["setup", "--remove-hooks"])
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(result.exception)
    assert claude.read_bytes() == jsonc
    assert "hooks" not in _read_json(cursor)
    assert "Skipped" in result.output


# --- unusable global config --------------------------------------------------------------------------------------


def _break_global_config(*, unknown_profile: bool = False) -> Path:
    path = global_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        'default_profile = "nope"\n' if unknown_profile else "default_profile = [broken\n", encoding="utf-8"
    )
    return path


def _config_row(checks: list[dict]) -> dict:
    rows = [c for c in checks if c["name"] == "Global config"]
    assert len(rows) == 1, checks
    return rows[0]


def test_doctor_reports_broken_config_file(git_repo: Path, user_home: Path) -> None:
    from aiorch.mcp import tools

    _break_global_config()
    result = runner.invoke(app, ["doctor", "--path", str(git_repo), "--no-ollama", "--json"])
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.exit_code == 1
    row = _config_row(json.loads(result.output)["checks"])
    assert row["status"] == "MISSING" and "ai-wrap init --global" in row["fix"]
    via_tool = _config_row(json.loads(tools._doctor_report(git_repo, {"no_ollama": True}))["checks"])
    assert via_tool == row


def test_doctor_reports_unknown_default_profile(git_repo: Path, user_home: Path) -> None:
    _break_global_config(unknown_profile=True)
    checks, healthy = build_doctor_checks(git_repo, _report([], reachable=True))
    row = _config_row(checks)
    assert row["status"] == "MISSING" and "ai-wrap init --global" in row["fix"]
    assert healthy is False


def test_setup_reports_broken_global_config_in_one_line(
    git_repo: Path, user_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _break_global_config()
    _patch_probe(monkeypatch, _report([]))
    dry = runner.invoke(app, ["setup", "--path", str(git_repo), "--refresh-ide", "--dry-run"])
    assert isinstance(dry.exception, SystemExit), repr(dry.exception)
    assert dry.exit_code == 1
    assert "Traceback" not in dry.output
    assert _squash(str(config)) in _squash(dry.output)
    assert "ai-wrap init --global" in _flat(dry.output)

    full = runner.invoke(app, ["setup", "--path", str(git_repo), "--yes", "--no-ollama"])
    assert isinstance(full.exception, SystemExit), repr(full.exception)
    assert full.exit_code == 1
    assert "Traceback" not in full.output
    assert _squash(str(config)) in _squash(full.output)
    assert "ai-wrap init --global" in _flat(full.output)


# --- a global config that cannot be loaded stops refresh and the toggle before any IDE write -----------------------


def _guarded_home(home: Path) -> dict[str, Path]:
    """Claude Code and the Antigravity plugin wired with the shell guard on."""
    paths = {"claude": home / ".claude" / "settings.json", "plugins": home / ".gemini" / "config" / "plugins"}
    wire_claude_hooks(paths["claude"], shell_guard=True)
    wire_antigravity_plugin(paths["plugins"], shell_guard=True)
    return paths


def _pre_tool_commands(settings: Path) -> list[str]:
    return [c for c in _claude_commands(_read_json(settings), "PreToolUse") if _is_ours(c)]


@pytest.mark.parametrize("dry_run", [False, True], ids=["write", "dry-run"])
def test_refresh_stops_when_the_global_config_cannot_be_loaded(
    dry_run: bool, git_repo: Path, user_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _guarded_home(user_home)
    _patch_probe(
        monkeypatch,
        _report(
            [
                _ide("antigravity", "Antigravity", user_home / ".gemini" / "config" / "mcp_config.json"),
                _ide("claude_code", "Claude Code", user_home / ".claude.json"),
            ]
        ),
    )
    config = _break_global_config()
    before = _snapshot(user_home)
    args = ["setup", "--path", str(git_repo), "--refresh-ide", *(["--dry-run"] if dry_run else [])]
    result = runner.invoke(app, args)
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.exit_code == 1
    assert "Traceback" not in result.output
    assert _squash(str(config)) in _squash(result.output)
    assert "ai-wrap init --global" in _flat(result.output)
    assert _snapshot(user_home) == before
    assert len(_pre_tool_commands(paths["claude"])) == 1
    assert "PreToolUse" in _read_json(paths["plugins"] / "ai-wrap" / "hooks.json")["ai-wrap-handoff"]


@pytest.mark.parametrize("flag", ["--shell-guard", "--no-shell-guard"])
@pytest.mark.parametrize("dry_run", [False, True], ids=["write", "dry-run"])
def test_shell_guard_toggle_stops_when_the_global_config_cannot_be_loaded(
    flag: str, dry_run: bool, user_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forbid_probe(monkeypatch)
    _guarded_home(user_home)
    config = _break_global_config()
    before = _snapshot(user_home)
    result = runner.invoke(app, ["setup", flag, *(["--dry-run"] if dry_run else [])])
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.exit_code == 1
    assert _squash(str(config)) in _squash(result.output)
    assert "ai-wrap init --global" in _flat(result.output)
    assert _snapshot(user_home) == before


def test_refresh_reads_shell_guard_from_a_config_with_an_unknown_profile(
    git_repo: Path, user_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _guarded_home(user_home)
    _patch_probe(monkeypatch, _report([_ide("claude_code", "Claude Code", user_home / ".claude.json")]))
    config = _break_global_config(unknown_profile=True)
    config.write_text('default_profile = "nope"\n\n[setup]\nshell_guard = true\n', encoding="utf-8")
    before = _snapshot(user_home)
    dry = runner.invoke(app, ["setup", "--path", str(git_repo), "--refresh-ide", "--dry-run"])
    assert isinstance(dry.exception, SystemExit) or dry.exception is None, repr(dry.exception)
    assert "Would update" not in dry.output
    assert _snapshot(user_home) == before
    result = runner.invoke(app, ["setup", "--path", str(git_repo), "--refresh-ide"])
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(result.exception)
    assert "Unchanged" in result.output
    assert len(_pre_tool_commands(paths["claude"])) == 1
    assert _snapshot(user_home) == before


# --- an unknown default_profile does not crash the probe (no probe mock) -----------------------------------------


def test_probe_machine_runs_with_an_unknown_default_profile(git_repo: Path, user_home: Path) -> None:
    _break_global_config(unknown_profile=True)
    assert probe_machine(git_repo, check_ollama=False).recommended_profile
    assert probe_machine(git_repo, check_ollama=False, cfg=GlobalConfig(default_profile="nope")).recommended_profile


@pytest.mark.parametrize("as_json", [True, False], ids=["json", "text"])
def test_doctor_shows_unknown_default_profile_as_a_row(git_repo: Path, user_home: Path, as_json: bool) -> None:
    _break_global_config(unknown_profile=True)
    result = runner.invoke(app, ["doctor", "--path", str(git_repo), "--no-ollama", *(["--json"] if as_json else [])])
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.exit_code == 1
    assert "Traceback" not in result.output
    if as_json:
        row = _config_row(json.loads(result.output)["checks"])
        assert row["status"] == "MISSING" and "nope" in row["detail"] and "ai-wrap init --global" in row["fix"]
    else:
        assert "Global config" in result.output


def test_mcp_doctor_returns_the_report_for_an_unknown_default_profile(git_repo: Path, user_home: Path) -> None:
    from aiorch.mcp import tools

    _break_global_config(unknown_profile=True)
    report = json.loads(tools._doctor_report(git_repo, {"no_ollama": True}))
    row = _config_row(report["checks"])
    assert row["status"] == "MISSING" and "nope" in row["detail"]
    assert report["healthy"] is False


# --- toggle guidance --------------------------------------------------------------------------------------------


def test_toggle_that_removes_only_the_pre_tool_handler_reports_the_change(
    user_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forbid_probe(monkeypatch)
    settings = user_home / ".claude" / "settings.json"
    _write_json(
        settings,
        {
            "hooks": {
                "PreToolUse": [
                    {"matcher": "Bash", "hooks": [_handler("ai-wrap hook-event pre-tool --format claude", 5)]}
                ]
            }
        },
    )
    result = runner.invoke(app, ["setup", "--no-shell-guard"])
    assert result.exit_code == 0, result.output
    assert "PreToolUse" not in _read_json(settings).get("hooks", {})
    flat = _flat(result.output)
    assert "not installed in any IDE" not in flat
    assert "Updated shell_guard = False (disabled)" in flat
    assert "Updated claude_code_hooks" in flat


def test_toggle_with_an_unreadable_claude_file_does_not_claim_hooks_are_missing(
    user_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forbid_probe(monkeypatch)
    settings = user_home / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True)
    stop = '{"hooks": [{"type": "command", "command": "ai-wrap hook-event stop"}]}'
    jsonc = f'{{\n  // mine\n  "hooks": {{"Stop": [{stop}]}}\n}}\n'.encode()
    settings.write_bytes(jsonc)
    result = runner.invoke(app, ["setup", "--shell-guard"])
    assert result.exit_code == 0, result.output
    flat = _flat(result.output)
    assert flat.count("Skipped Claude Code:") == 1
    assert "not installed in any IDE" not in flat
    assert settings.read_bytes() == jsonc


# --- refresh hint -----------------------------------------------------------------------------------------------


def _hint(output: str) -> str | None:
    flat = _flat(output)
    if "Left alone (not wired by ai-wrap yet):" not in flat:
        return None
    return flat.split("Left alone (not wired by ai-wrap yet):", 1)[1].split(". Run `ai-wrap setup`", 1)[0].strip()


def test_refresh_hint_counts_the_antigravity_plugin_mcp_config_as_wired(
    git_repo: Path, user_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wire_antigravity_plugin(user_home / ".gemini" / "config" / "plugins", include_mcp=True)
    _patch_probe(
        monkeypatch, _report([_ide("antigravity", "Antigravity", user_home / ".gemini" / "config" / "mcp_config.json")])
    )
    result = runner.invoke(app, ["setup", "--path", str(git_repo), "--refresh-ide"])
    assert result.exit_code == 0, result.output
    assert _hint(result.output) is None, result.output


def test_refresh_hint_leaves_out_a_part_that_was_skipped(
    git_repo: Path, user_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mcp = user_home / ".cursor" / "mcp.json"
    mcp.parent.mkdir()
    jsonc = b'{\n  // mine\n  "mcpServers": {"ai-wrap": {"command": "x"}}\n}\n'
    mcp.write_bytes(jsonc)
    _patch_probe(monkeypatch, _report([_ide("cursor", "Cursor", mcp)]))
    result = runner.invoke(app, ["setup", "--path", str(git_repo), "--refresh-ide"])
    assert result.exit_code == 0, result.output
    assert _flat(result.output).count("Skipped Cursor:") == 1
    assert _hint(result.output) == "Cursor hooks"
    assert mcp.read_bytes() == jsonc


# --- unreadable hook files during setup and refresh -------------------------------------------------------------


def test_setup_continues_past_an_unreadable_hooks_file(
    git_repo: Path, user_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (user_home / ".cursor").mkdir()
    (user_home / ".codex").mkdir()
    codex = user_home / ".codex" / "hooks.json"
    jsonc = b'{\n  // mine\n  "hooks": {}\n}\n'
    codex.write_bytes(jsonc)
    _patch_probe(
        monkeypatch,
        _report([_ide("codex", "Codex CLI", codex), _ide("cursor", "Cursor", user_home / ".cursor" / "mcp.json")]),
    )
    result = runner.invoke(app, ["setup", "--path", str(git_repo), "--yes", "--no-ollama", "--write-ide"])
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(result.exception)
    flat = _flat(result.output)
    assert flat.count("Skipped Codex CLI:") == 1 and "add ai-wrap's hook entries by hand" in flat
    assert "ai-wrap mcp config" not in flat
    assert codex.read_bytes() == jsonc
    assert "ai-wrap" in _read_json(user_home / ".cursor" / "mcp.json")["mcpServers"]
    assert any(_is_ours(e.get("command")) for e in _read_json(user_home / ".cursor" / "hooks.json")["hooks"]["stop"])


def test_refresh_continues_past_an_unreadable_hooks_file(
    git_repo: Path, user_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    claude = user_home / ".claude" / "settings.json"
    claude.parent.mkdir()
    jsonc = b'{\n  // mine\n  "hooks": {}\n}\n'
    claude.write_bytes(jsonc)
    cursor_hooks = user_home / ".cursor" / "hooks.json"
    wire_cursor_hooks(cursor_hooks)
    stale = cursor_hooks.read_bytes().replace(b"stop", b"stop --format claude")
    cursor_hooks.write_bytes(stale)
    _patch_probe(
        monkeypatch,
        _report(
            [
                _ide("claude_code", "Claude Code", user_home / ".claude.json"),
                _ide("cursor", "Cursor", user_home / ".cursor" / "mcp.json"),
            ]
        ),
    )
    result = runner.invoke(app, ["setup", "--path", str(git_repo), "--refresh-ide"])
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(result.exception)
    assert _flat(result.output).count("Skipped Claude Code:") == 1
    assert claude.read_bytes() == jsonc
    assert "Updated" in result.output
    assert cursor_hooks.read_bytes() != stale


# --- Antigravity hooks file that is not UTF-8 ---------------------------------------------------------------------


def _non_utf8_plugin(home: Path) -> Path:
    plugins = home / ".gemini" / "config" / "plugins"
    wire_antigravity_plugin(plugins)
    hooks = plugins / "ai-wrap" / "hooks.json"
    hooks.write_bytes(b'\xff\xfe{"x": 1}')
    return hooks


def test_toggle_handles_a_non_utf8_antigravity_hooks_file(user_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _forbid_probe(monkeypatch)
    hooks = _non_utf8_plugin(user_home)
    result = runner.invoke(app, ["setup", "--shell-guard"])
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.exit_code == 0, result.output
    assert "codec" not in result.output
    assert hooks.with_name("hooks.json.ai-wrap.bak").read_bytes() == b'\xff\xfe{"x": 1}'
    assert "PreToolUse" in _read_json(hooks)["ai-wrap-handoff"]


def test_toggle_reports_an_antigravity_file_error_in_one_line(user_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _forbid_probe(monkeypatch)
    wire_antigravity_plugin(user_home / ".gemini" / "config" / "plugins")

    def refuse(*_args, **_kwargs):
        raise PermissionError("access denied")

    monkeypatch.setattr("aiorch.system.wizard.wire_antigravity_plugin", refuse)
    result = runner.invoke(app, ["setup", "--shell-guard"])
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.exit_code == 0, result.output
    flat = _flat(result.output)
    assert flat.count("Skipped Antigravity: access denied") == 1
    assert "not installed in any IDE" not in flat


def test_refresh_handles_a_non_utf8_antigravity_hooks_file(
    git_repo: Path, user_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hooks = _non_utf8_plugin(user_home)
    _patch_probe(
        monkeypatch, _report([_ide("antigravity", "Antigravity", user_home / ".gemini" / "config" / "mcp_config.json")])
    )
    result = runner.invoke(app, ["setup", "--path", str(git_repo), "--refresh-ide"])
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(result.exception)
    assert "codec" not in result.output
    assert hooks.with_name("hooks.json.ai-wrap.bak").read_bytes() == b'\xff\xfe{"x": 1}'


# --- wording of unchanged results and of printed paths ----------------------------------------------------------


def test_second_refresh_and_remove_report_unchanged(
    git_repo: Path, user_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wire_cursor_hooks(user_home / ".cursor" / "hooks.json")
    _patch_probe(monkeypatch, _report([_ide("cursor", "Cursor", user_home / ".cursor" / "mcp.json")]))
    again = runner.invoke(app, ["setup", "--path", str(git_repo), "--refresh-ide"])
    assert again.exit_code == 0, again.output
    flat = _flat(again.output)
    assert "Unchanged Cursor" in flat and "Updated" not in flat and "Would update" not in flat
    dry = runner.invoke(app, ["setup", "--path", str(git_repo), "--refresh-ide", "--dry-run"])
    assert "Unchanged Cursor" in _flat(dry.output) and "Would update" not in dry.output

    plain = user_home / ".claude" / "settings.json"
    _write_json(plain, {"model": "x"})
    removed = runner.invoke(app, ["setup", "--remove-hooks"])
    assert removed.exit_code == 0, removed.output
    assert "Unchanged claude_code_hooks" in _flat(removed.output)
    assert "Removed claude_code_hooks" not in _flat(removed.output)


def _skipped_output(name: str, message: str, width: int = 40) -> str:
    buffer = io.StringIO()
    _print_skipped(Console(file=buffer, width=width, force_terminal=False), name, ValueError(message))
    return buffer.getvalue()


def test_skipped_line_shows_control_and_bidi_characters_as_escapes() -> None:
    out = _skipped_output("Cur\x1bsor", "a\x1b[31mb\x07c\nd x\u202ey\u2066z\u2028 caf\u00e9 \u7528\u6237 \ud83d")
    assert out.count("\n") == 1
    assert not any(ord(ch) < 0x20 and ch != "\n" for ch in out)
    assert "\u202e" not in out and "\u2066" not in out and "\u2028" not in out and "\x1b" not in out
    assert "Cur\\x1bsor" in out
    assert "a\\x1b[31mb\\x07c\\x0ad x\\u202ey\\u2066z\\u2028 caf\u00e9 \u7528\u6237 \\ud83d" in out


def test_skipped_line_is_not_wrapped_at_the_console_width() -> None:
    long_path = "C:/Users/someone/" + "deep-folder/" * 8 + "mcp.json"
    out = _skipped_output("Cursor", f"Left {long_path} unchanged: it is not UTF-8 text.")
    assert out.count("\n") == 1 and long_path in out
