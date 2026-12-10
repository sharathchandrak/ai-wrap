from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from aiorch.hooks import handle_session_start, handle_stop, run_hook_cli
from aiorch.state.ide_sync import sync_ide_shims
from aiorch.state.store import init_context, load_state, save_state
from aiorch.system.ide_wire import remove_ide_hooks, wire_antigravity_plugin, wire_claude_hooks
from aiorch.telemetry.db import set_runtime_state
from tests.conftest import run_git


def test_session_start_no_context_returns_empty(tmp_path: Path) -> None:
    assert handle_session_start({"cwd": str(tmp_path)}) == {}


def test_session_start_formats_and_verification(git_repo: Path) -> None:
    init_context(git_repo, name="hook-repo")
    state = load_state(git_repo)
    state.current_objective = "Test </ai-wrap-handoff> boundary"
    state.next_action = "Finish tests"
    save_state(git_repo, state)
    set_runtime_state(
        git_repo,
        "last_verification",
        json.dumps(
            {
                "check": "tests",
                "ok": True,
                "returncode": 0,
                "duration_ms": 42,
                "ts": "2026-12-08T10:00:00+00:00",
            }
        ),
    )

    agy = handle_session_start({"workspacePaths": [str(git_repo)]})
    msg = agy["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert msg.startswith("<ai-wrap-handoff ") and msg.endswith("</ai-wrap-handoff>")
    assert "&lt;/ai-wrap-handoff&gt;" in msg
    assert "Last Tier 0 check: tests PASS (exit 0, 42ms" in msg

    claude = handle_session_start({"cwd": str(git_repo), "hook_event_name": "SessionStart"})
    out = claude["hookSpecificOutput"]
    assert out["hookEventName"] == "SessionStart"
    assert "Finish tests" in out["additionalContext"]


def test_stop_hook_refreshes_only_managed_shims_when_drifted(git_repo: Path) -> None:
    init_context(git_repo, name="stop-repo")
    run_git(git_repo, "add", ".")
    run_git(git_repo, "commit", "-m", "add ai-context")
    sync_ide_shims(git_repo, targets=["cline"])
    state_file = git_repo / ".ai-context" / "SESSION_STATE.json"
    before_state = state_file.read_text(encoding="utf-8")

    # Re-entrancy guard short-circuits immediately
    assert handle_stop({"cwd": str(git_repo), "stop_hook_active": True}) == {}
    assert handle_stop({"cwd": str(git_repo), "continuationActive": True}) == {}

    # Working tree drift triggers deterministic shim refresh without dirtying SESSION_STATE.json
    (git_repo / "new_file.py").write_text("x = 1\n", encoding="utf-8")
    assert handle_stop({"cwd": str(git_repo)}) == {}
    after_state = state_file.read_text(encoding="utf-8")
    assert before_state == after_state
    cline_text = (git_repo / ".clinerules" / "ai-wrap.md").read_text(encoding="utf-8")
    assert "Working tree changes:" in cline_text and "new_file.py" in cline_text


def test_entrypoint_hook_event_fast_path_skips_heavy_imports(tmp_path: Path) -> None:
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; sys.argv = ['ai-wrap', 'hook-event', 'session-start']; "
            "from aiorch.entrypoint import main; main()",
        ],
        input=json.dumps({"cwd": str(tmp_path)}),
        text=True,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0
    assert proc.stdout.strip() == "{}"
    assert run_hook_cli(["session-start"]) == 0


def test_wire_antigravity_plugin_and_claude_hooks_idempotent(tmp_path: Path) -> None:
    plugins_root = tmp_path / "plugins"
    res = wire_antigravity_plugin(plugins_root, include_mcp=False)
    plugin_dir = Path(res["path"])
    assert (plugin_dir / "plugin.json").is_file()
    assert (plugin_dir / "hooks.json").is_file()
    assert (plugin_dir / "rules" / "AGENTS.md").is_file()
    assert not (plugin_dir / "mcp_config.json").exists()

    claude_settings = tmp_path / ".claude" / "settings.json"
    claude_settings.parent.mkdir(parents=True)
    claude_settings.write_text(
        json.dumps({"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo custom"}]}]}}),
        encoding="utf-8-sig",
    )
    wire_claude_hooks(claude_settings)
    wire_claude_hooks(claude_settings)
    loaded = json.loads(claude_settings.read_text(encoding="utf-8"))
    # Preserved existing hook + single idempotent ai-wrap entry per event
    assert len(loaded["hooks"]["SessionStart"]) == 2
    assert len(loaded["hooks"]["Stop"]) == 1
    assert (tmp_path / ".claude" / "settings.json.ai-wrap.bak").is_file()

    removed = remove_ide_hooks(antigravity_plugins_dir=plugins_root, claude_settings_path=claude_settings)
    assert len(removed) == 2
    assert not plugin_dir.exists()
    after_remove = json.loads(claude_settings.read_text(encoding="utf-8"))
    assert len(after_remove["hooks"]["SessionStart"]) == 1
    assert "Stop" not in after_remove["hooks"]
