from __future__ import annotations

import json
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from aiorch.cli import app
from aiorch.cli_monitors import parse_duration_seconds
from aiorch.config import atomic_write_text, file_lock
from aiorch.state.ide_sync import sync_ide_shims
from aiorch.state.store import StateError, init_context, install_post_commit_hook, load_state
from aiorch.state.tier0 import run_check
from aiorch.status import status_report
from aiorch.system.clipboard import copy_to_clipboard
from tests.conftest import mock_ollama_client, run_git, write_large_change

runner = CliRunner()


def test_parse_duration_seconds() -> None:
    assert parse_duration_seconds("90s") == 90
    assert parse_duration_seconds("30m") == 1800
    assert parse_duration_seconds("5h") == 18000
    assert parse_duration_seconds("1d") == 86400
    assert parse_duration_seconds("15") == 900
    assert parse_duration_seconds("2h30m") == 9000
    assert parse_duration_seconds("1h 15m") == 4500
    assert parse_duration_seconds("45m") == 2700
    with pytest.raises(typer.BadParameter):
        parse_duration_seconds("abc")
    with pytest.raises(typer.BadParameter):
        parse_duration_seconds("0h")
    with pytest.raises(typer.BadParameter):
        parse_duration_seconds("0h0m")


def test_resume_cli_cooldown_shims_and_status_integration(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    init_context(git_repo, name="resume-proj")
    sync_ide_shims(git_repo, targets=["cline"])
    (git_repo / "app.py").write_text("print('hi')\n", encoding="utf-8")

    monkeypatch.setattr(
        "aiorch.state.tier0.available_checks", lambda root: {"okcheck": ["python", "-c", "print('ok')"]}
    )
    res_check = run_check(git_repo, "okcheck")
    assert res_check.ok is True

    out = runner.invoke(
        app,
        ["resume", "--path", str(git_repo), "--cooldown", "antigravity", "--for", "5h", "--json"],
    )
    assert out.exit_code == 0, out.output
    payload = json.loads(out.output)
    assert ".clinerules/ai-wrap.md" in payload["refreshed_shims"]
    assert any(c["provider"] == "antigravity" for c in payload["active_cooldowns"])
    assert "Last Tier 0 check: okcheck PASS" in payload["brief"]

    rep = status_report(git_repo)
    assert rep["providers"]["antigravity"]["cooldown_until"] is not None
    assert rep["handoff"]["last_verification"]["check"] == "okcheck"

    cleared = runner.invoke(
        app,
        ["resume", "--path", str(git_repo), "--clear-cooldown", "antigravity", "--json"],
    )
    assert cleared.exit_code == 0
    assert not any(c["provider"] == "antigravity" for c in json.loads(cleared.output)["active_cooldowns"])


def test_resume_distill_graceful_fallback(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    init_context(git_repo, name="distill-proj")
    write_large_change(git_repo)
    monkeypatch.setattr("aiorch.compress.diff_compressor.make_client", lambda: mock_ollama_client())
    ok = runner.invoke(app, ["resume", "--path", str(git_repo), "--distill", "--json"])
    assert ok.exit_code == 0
    brief = json.loads(ok.output)["brief"]
    assert "Add Phase 2 compression" in brief
    assert not (git_repo / ".ai-context" / "local" / "logs" / "captures").exists()  # distill writes no capture

    run_git(git_repo, "add", "app.py")
    from aiorch.compress.ollama_client import OllamaOfflineError

    def _offline():
        raise OllamaOfflineError("offline")

    monkeypatch.setattr("aiorch.compress.diff_compressor.make_client", _offline)
    degraded = runner.invoke(app, ["resume", "--path", str(git_repo), "--distill", "--json"])
    assert degraded.exit_code == 0
    payload = json.loads(degraded.output)
    assert any(w.startswith("local LLM unavailable:") for w in payload["warnings"])
    assert len(load_state(git_repo).ai_brief) <= 2400


def test_clipboard_fallback_and_lock_helpers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "sample.txt"
    atomic_write_text(target, "hello\n")
    mtime_before = target.stat().st_mtime_ns
    atomic_write_text(target, "hello\n")  # byte-identical fast path
    assert target.stat().st_mtime_ns == mtime_before

    with file_lock(tmp_path / "state.lock"):
        atomic_write_text(target, "locked\n")
    assert target.read_text(encoding="utf-8") == "locked\n"

    monkeypatch.setattr("aiorch.system.clipboard.sys.platform", "linux")
    monkeypatch.setattr("aiorch.system.clipboard._linux_clipboard_cmd", lambda: None)
    fb = tmp_path / "resume_prompt.txt"
    copied, msg = copy_to_clipboard("brief text", fallback_file=fb)
    assert copied is False and "saved to" in msg
    assert fb.read_text(encoding="utf-8") == "brief text\n"

    with pytest.raises(StateError, match="not a git repository"):
        install_post_commit_hook(tmp_path)


def test_build_handoff_prompt_is_compact_without_raw_handoff_duplication(git_repo: Path) -> None:
    from aiorch.state.brief import build_handoff_prompt
    from aiorch.state.store import load_state, save_state

    init_context(git_repo, name="compact-proj")
    state = load_state(git_repo)
    state.current_objective = "Ship compact briefs"
    state.next_action = "Review the diff"
    save_state(git_repo, state)
    (git_repo / "wip.py").write_text("x = 1\n", encoding="utf-8")

    brief = build_handoff_prompt(git_repo)
    assert "# Handoff" not in brief
    assert brief.count("Objective:") == 1
    assert "Branch: main" in brief and "HEAD:" in brief
    assert "wip.py" in brief
    assert "HANDOFF.md" not in brief.split("Working tree changes:")[-1]
    assert "Diff brief:" not in brief

    state = load_state(git_repo)
    state.ai_brief = "BRIEF-TEXT-XYZ"
    save_state(git_repo, state)
    with_brief = build_handoff_prompt(git_repo)
    assert "Diff brief:\nBRIEF-TEXT-XYZ" in with_brief
