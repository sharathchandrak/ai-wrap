from __future__ import annotations

import contextlib
import json
import subprocess
import sys
from pathlib import Path

from aiorch.hooks import handle_session_start, handle_stop, run_hook_cli
from aiorch.state.ide_sync import sync_ide_shims
from aiorch.state.store import init_context, load_state, save_state
from aiorch.system.ide_wire import (
    remove_ide_hooks,
    wire_antigravity_plugin,
    wire_claude_hooks,
    wire_codex_hooks,
    wire_cursor_hooks,
)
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


# --------------------------------------------------------------------------- Phase A1 Stage 2: receipts & purity


def _bare_context(root: Path, *, objective: str = "Ship it") -> None:
    ctx = root / ".ai-context"
    ctx.mkdir(parents=True, exist_ok=True)
    (ctx / "SESSION_STATE.json").write_text(
        json.dumps({"project": {"name": "demo", "stack": "python"}, "current_objective": objective}), encoding="utf-8"
    )


def _receipt(root: Path) -> dict:
    return json.loads((root / ".ai-context" / "local" / "last_hook.json").read_text(encoding="utf-8"))


def test_read_last_verification_handles_hash_and_percent_in_repo_path(tmp_path: Path) -> None:
    from aiorch.hooks import _read_last_verification

    for name in ("proj#1", "proj%20x"):
        root = tmp_path / name
        _bare_context(root)
        set_runtime_state(
            root,
            "last_verification",
            json.dumps({"check": "tests", "ok": False, "returncode": 2, "duration_ms": 7, "ts": "2026-01-01T00:00:00"}),
        )
        assert "tests FAIL (exit 2" in _read_last_verification(root)


def test_hook_receipts_use_two_non_clobbering_slots(tmp_path: Path) -> None:
    _bare_context(tmp_path)
    handle_session_start({"cwd": str(tmp_path)}, fmt="claude")
    first = _receipt(tmp_path)
    assert first["schema_version"] == 1 and first["event"] == "session_start"
    assert first["session_start"]["format"] == "claude" and first["session_start"]["truncated"] is False
    assert first["session_start"]["injected_chars"] > 0

    # Stop with ZERO managed shims still records its slot and preserves session_start.
    assert handle_stop({"cwd": str(tmp_path)}, fmt="antigravity") == {}
    second = _receipt(tmp_path)
    assert second["event"] == "stop" and second["stop"] == {
        "ts": second["stop"]["ts"],
        "format": "antigravity",
        "shims_refreshed": False,
    }
    assert second["session_start"] == first["session_start"]


def test_session_start_receipt_flags_truncation(tmp_path: Path) -> None:
    _bare_context(tmp_path, objective="x" * 5000)
    out = handle_session_start({"cwd": str(tmp_path)})
    assert "handoff truncated by ai-wrap" in out["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert _receipt(tmp_path)["session_start"]["truncated"] is True


def test_receipt_recovers_from_non_dict_json_and_skips_uninitialized_repos(tmp_path: Path) -> None:
    from aiorch.hooks import _update_hook_receipt

    _update_hook_receipt(tmp_path, slot="stop", data={"ts": "t"})
    assert not (tmp_path / ".ai-context").exists()  # uninitialized repos get zero files

    _bare_context(tmp_path)
    target = tmp_path / ".ai-context" / "local" / "last_hook.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    for garbage in ("[]", "{not json", '"str"'):
        target.write_text(garbage, encoding="utf-8")
        _update_hook_receipt(tmp_path, slot="stop", data={"ts": "t2", "format": "claude", "shims_refreshed": False})
        assert _receipt(tmp_path)["stop"]["ts"] == "t2"


def test_receipt_writes_fail_open_on_unwritable_or_locked_state(tmp_path: Path, monkeypatch) -> None:
    import aiorch.hooks as hooks

    _bare_context(tmp_path)
    # A *file* where the local/ directory should be -> mkdir raises OSError -> swallowed.
    (tmp_path / ".ai-context" / "local").write_text("blocker", encoding="utf-8")
    hooks._update_hook_receipt(tmp_path, slot="stop", data={"ts": "t"})
    assert handle_session_start({"cwd": str(tmp_path)})  # still injects the brief
    (tmp_path / ".ai-context" / "local").unlink()

    @contextlib.contextmanager
    def busy(_path: Path):
        raise TimeoutError("busy")
        yield  # pragma: no cover

    monkeypatch.setattr(hooks, "_hook_receipt_lock", busy)
    hooks._update_hook_receipt(tmp_path, slot="stop", data={"ts": "t"})
    assert not (tmp_path / ".ai-context" / "local" / "last_hook.json").exists()


def test_hook_receipt_lock_times_out_when_another_holder_has_it(tmp_path: Path) -> None:
    import pytest

    import aiorch.hooks as hooks

    lock = tmp_path / "x.lock"
    with hooks._hook_receipt_lock(lock):
        with pytest.raises(TimeoutError):
            with hooks._hook_receipt_lock(lock):
                pass
    with hooks._hook_receipt_lock(lock):  # released after the first holder exits
        pass


def test_replace_with_budget_retries_then_raises(tmp_path: Path, monkeypatch) -> None:
    import pytest

    import aiorch.hooks as hooks

    now = {"t": 0.0}
    sleeps: list[float] = []

    def fake_monotonic() -> float:
        return now["t"]

    def fake_sleep(dt: float) -> None:
        sleeps.append(dt)
        now["t"] += dt

    monkeypatch.setattr(hooks.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(hooks.time, "sleep", fake_sleep)

    calls = {"n": 0}

    def flaky(src: str, dst: Path) -> None:
        calls["n"] += 1
        if calls["n"] < 3:
            raise PermissionError("busy")

    monkeypatch.setattr(hooks.os, "replace", flaky)
    hooks._replace_with_budget("a", tmp_path / "b")
    assert calls["n"] == 3
    assert len(sleeps) == 2

    monkeypatch.setattr(hooks.os, "replace", lambda s, d: (_ for _ in ()).throw(PermissionError("always")))
    with pytest.raises(PermissionError):
        hooks._replace_with_budget("a", tmp_path / "b")


def test_write_receipt_cleans_temp_file_when_replace_fails(tmp_path: Path, monkeypatch) -> None:
    import pytest

    import aiorch.hooks as hooks

    monkeypatch.setattr(hooks, "_replace_with_budget", lambda s, d: (_ for _ in ()).throw(OSError("nope")))
    with pytest.raises(OSError):
        hooks._write_receipt(tmp_path / "last_hook.json", {"a": 1})
    assert list(tmp_path.glob(".last_hook.*")) == []


def test_hook_fast_paths_never_import_heavy_modules(tmp_path: Path) -> None:
    _bare_context(tmp_path)
    code = (
        "import json, sys\n"
        "from aiorch.hooks import run_hook_cli\n"
        "for ev in ('session-start', 'stop'):\n"
        "    sys.stdin = __import__('io').StringIO(json.dumps({'cwd': sys.argv[1]}))\n"
        "    assert run_hook_cli([ev]) == 0\n"
        "heavy = {'pydantic', 'httpx', 'typer', 'rich', 'aiorch.config'} & set(sys.modules)\n"
        "print('HEAVY=' + ','.join(sorted(heavy)))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path)], capture_output=True, text=True, check=False, timeout=60
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip().splitlines()[-1] == "HEAVY="
    assert (tmp_path / ".ai-context" / "local" / "last_hook.json").is_file()


def test_cursor_and_codex_hook_formats_and_loop_guard(git_repo: Path) -> None:
    init_context(git_repo, name="multi-ide-repo")
    run_git(git_repo, "add", ".")
    run_git(git_repo, "commit", "-m", "add ai-context")
    sync_ide_shims(git_repo, targets=["cursor"])

    # Auto-detect Cursor via workspace_roots even when session_id is present
    cur_auto = handle_session_start({"workspace_roots": [str(git_repo)], "session_id": "cur-1"})
    assert "<ai-wrap-handoff" in cur_auto["additional_context"]
    assert "hookSpecificOutput" not in cur_auto
    assert _receipt(git_repo)["session_start"]["format"] == "cursor"

    # Explicit --format cursor + loop_count guard on stop
    cur_explicit = handle_session_start({"cwd": str(git_repo)}, fmt="cursor")
    assert "<ai-wrap-handoff" in cur_explicit["additional_context"]

    (git_repo / "cursor_change.py").write_text("y = 2\n", encoding="utf-8")
    assert handle_stop({"workspace_roots": [str(git_repo)], "loop_count": 1}, fmt="cursor") == {}
    assert "cursor_change.py" not in (git_repo / ".cursor" / "rules" / "ai-wrap.mdc").read_text(encoding="utf-8")

    assert handle_stop({"workspace_roots": [str(git_repo)], "loop_count": 0}, fmt="cursor") == {}
    assert "cursor_change.py" in (git_repo / ".cursor" / "rules" / "ai-wrap.mdc").read_text(encoding="utf-8")
    assert _receipt(git_repo)["stop"]["format"] == "cursor"

    # Codex CLI SessionStart format
    codex_out = handle_session_start({"cwd": str(git_repo), "hook_event_name": "SessionStart"}, fmt="codex")
    assert codex_out["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert "<ai-wrap-handoff" in codex_out["hookSpecificOutput"]["additionalContext"]
    assert _receipt(git_repo)["session_start"]["format"] == "codex"


def test_wire_cursor_and_codex_hooks_idempotent_and_remove_all(tmp_path: Path) -> None:
    plugins_root = tmp_path / "plugins"
    wire_antigravity_plugin(plugins_root, include_mcp=False)

    claude_settings = tmp_path / ".claude" / "settings.json"
    wire_claude_hooks(claude_settings)

    cursor_hooks = tmp_path / ".cursor" / "hooks.json"
    cursor_hooks.parent.mkdir(parents=True)
    cursor_hooks.write_text(
        json.dumps({"version": 1, "hooks": {"sessionStart": [{"command": "echo custom"}], "beforeShell": []}}),
        encoding="utf-8",
    )
    res_cur = wire_cursor_hooks(cursor_hooks)
    wire_cursor_hooks(cursor_hooks)
    assert res_cur["ide"] == "cursor_hooks" and (tmp_path / ".cursor" / "hooks.json.ai-wrap.bak").is_file()
    loaded_cur = json.loads(cursor_hooks.read_text(encoding="utf-8"))
    assert loaded_cur["version"] == 1
    assert len(loaded_cur["hooks"]["sessionStart"]) == 2
    assert len(loaded_cur["hooks"]["stop"]) == 1
    assert "--format cursor" in loaded_cur["hooks"]["sessionStart"][1]["command"]

    codex_hooks = tmp_path / ".codex" / "hooks.json"
    codex_hooks.parent.mkdir(parents=True)
    codex_hooks.write_text(
        json.dumps({"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo keep"}]}]}}),
        encoding="utf-8",
    )
    res_codex = wire_codex_hooks(codex_hooks)
    wire_codex_hooks(codex_hooks)
    assert res_codex["ide"] == "codex_hooks" and (tmp_path / ".codex" / "hooks.json.ai-wrap.bak").is_file()
    loaded_codex = json.loads(codex_hooks.read_text(encoding="utf-8"))
    assert len(loaded_codex["hooks"]["SessionStart"]) == 2
    assert len(loaded_codex["hooks"]["Stop"]) == 1
    assert "--format codex" in loaded_codex["hooks"]["SessionStart"][1]["hooks"][0]["command"]

    removed = remove_ide_hooks(
        antigravity_plugins_dir=plugins_root,
        claude_settings_path=claude_settings,
        cursor_hooks_path=cursor_hooks,
        codex_hooks_path=codex_hooks,
    )
    assert {r["ide"] for r in removed} == {"antigravity_hooks", "claude_code_hooks", "cursor_hooks", "codex_hooks"}
    after_cur = json.loads(cursor_hooks.read_text(encoding="utf-8"))
    assert len(after_cur["hooks"]["sessionStart"]) == 1 and "stop" not in after_cur["hooks"]
    after_codex = json.loads(codex_hooks.read_text(encoding="utf-8"))
    assert len(after_codex["hooks"]["SessionStart"]) == 1 and "Stop" not in after_codex["hooks"]


def test_session_start_injects_warm_context_detects_dirty_edit_staleness_and_stop_refreshes_without_shims(
    git_repo: Path,
) -> None:
    from aiorch.state.store import init_context, load_state, save_state
    from aiorch.state.warm_context import warm_context_path

    init_context(git_repo)
    (git_repo / "app.py").write_text("def greet() -> str:\n    return 'v1'\n", encoding="utf-8")
    state = load_state(git_repo)
    state.current_objective = "Warm resume test"
    save_state(git_repo, state, trigger="update")

    # 1. SessionStart injects human objective + warm symbols without truncating human block
    out1 = handle_session_start({"cwd": str(git_repo)}, fmt="antigravity")
    msg1 = out1["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "Warm resume test" in msg1
    assert "def greet() -> str [L1-2]" in msg1
    assert "stale warm snapshot" not in msg1.lower()
    assert _receipt(git_repo)["session_start"]["truncated"] is False

    # 2. Mutating dirty app.py makes warm_context stale -> SessionStart flags it via fast os.stat check
    (git_repo / "app.py").write_text(
        "def greet() -> str:\n    return 'v2_longer_body'\n\ndef extra() -> None:\n    pass\n",
        encoding="utf-8",
    )
    out2 = handle_session_start({"cwd": str(git_repo)}, fmt="antigravity")
    msg2 = out2["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "stale warm snapshot" in msg2.lower()

    # 3. Stop hook WITH ZERO SHIMS still refreshes warm_context.json when dirty files drifted!
    assert handle_stop({"cwd": str(git_repo)}, fmt="antigravity") == {}
    wdata = json.loads(warm_context_path(git_repo).read_text(encoding="utf-8"))
    assert "def extra() -> None [L4-5]" in wdata["hot_symbols"]
    out3 = handle_session_start({"cwd": str(git_repo)}, fmt="antigravity")
    msg3 = out3["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "stale warm snapshot" not in msg3.lower()


def test_session_start_oversized_warm_context_never_truncates_human_handoff(tmp_path: Path) -> None:
    _bare_context(tmp_path, objective="Keep human objective intact")
    warm = tmp_path / ".ai-context" / "local" / "warm_context.json"
    warm.parent.mkdir(parents=True, exist_ok=True)
    warm.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "head_sha": "",
                "dirty_hash": "abc",
                "dirty_files": [],
                "hot_symbols": "y\n" * 3000,
                "diff_skeleton": "",
                "cached_qa_topics": [],
            }
        ),
        encoding="utf-8",
    )
    out = handle_session_start({"cwd": str(tmp_path)}, fmt="antigravity")
    msg = out["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "Keep human objective intact" in msg
    assert "warm truncated" in msg.lower()
    assert _receipt(tmp_path)["session_start"]["truncated"] is False


def test_last_verification_surfaces_capture_and_excerpt_and_corrupt_warm_fails_open(tmp_path: Path) -> None:
    _bare_context(tmp_path, objective="Inspect verification excerpt")
    set_runtime_state(
        tmp_path,
        "last_verification",
        json.dumps(
            {
                "check": "tests",
                "ok": False,
                "returncode": 1,
                "duration_ms": 19,
                "ts": "2026-12-11T18:00:00+00:00",
                "capture_path": ".ai-context/local/logs/captures/tier0-1.log",
                "excerpt": "AssertionError: bad\n  at test_app.py:12",
            }
        ),
    )
    warm = tmp_path / ".ai-context" / "local" / "warm_context.json"
    warm.parent.mkdir(parents=True, exist_ok=True)
    warm.write_text("{corrupt json", encoding="utf-8")

    out = handle_session_start({"cwd": str(tmp_path)}, fmt="antigravity")
    msg = out["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "Inspect verification excerpt" in msg
    assert "| capture: .ai-context/local/logs/captures/tier0-1.log" in msg
    assert "| excerpt: AssertionError: bad at test_app.py:12" in msg


def test_corrupted_nul_byte_path_in_warm_context_fails_open(tmp_path: Path) -> None:
    from aiorch.hooks import _dirty_stats
    from aiorch.state.brief import build_handoff_prompt
    from aiorch.state.repomap import build_hot_symbols_snippet

    _bare_context(tmp_path, objective="Fail open on NUL path")
    warm = tmp_path / ".ai-context" / "local" / "warm_context.json"
    warm.parent.mkdir(parents=True, exist_ok=True)
    warm.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "head_sha": "",
                "dirty_hash": "abc",
                "dirty_files": [{"path": "bad\x00.py", "mtime_ns": 1, "size": 1}],
                "hot_symbols": "app.py:\n  def ok() [L1-2]",
                "diff_skeleton": "",
                "cached_qa_topics": [],
            }
        ),
        encoding="utf-8",
    )

    out = handle_session_start({"cwd": str(tmp_path)}, fmt="antigravity")
    msg = out["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "Fail open on NUL path" in msg
    assert "stale warm snapshot" in msg.lower()

    brief = build_handoff_prompt(tmp_path, include_warm=True)
    assert "Fail open on NUL path" in brief
    assert "stale warm snapshot" in brief.lower()

    assert build_hot_symbols_snippet(tmp_path, ["bad\x00.py"]) == ""
    assert _dirty_stats(tmp_path, [("??", "bad\x00.py")]) == []
