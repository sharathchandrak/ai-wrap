from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aiorch.cli import app
from aiorch.state.ide_sync import MANAGED_MARKER, IdeSyncError, clean_ide_shims, sync_ide_shims
from aiorch.state.store import init_context

runner = CliRunner()


def test_sync_ide_shims_git_exclude_guard_and_clean(git_repo: Path) -> None:
    init_context(git_repo)
    res = sync_ide_shims(git_repo)
    assert res == {
        "written": [".claude/CLAUDE.local.md", ".cursor/rules/ai-wrap.mdc", ".clinerules/ai-wrap.md"],
        "excluded": True,
    }

    claude_shim = (git_repo / ".claude" / "CLAUDE.local.md").read_text(encoding="utf-8")
    cursor_shim = (git_repo / ".cursor" / "rules" / "ai-wrap.mdc").read_text(encoding="utf-8")
    cline_shim = (git_repo / ".clinerules" / "ai-wrap.md").read_text(encoding="utf-8")
    assert MANAGED_MARKER in claude_shim and "<ai-wrap-handoff" in claude_shim
    assert MANAGED_MARKER in cline_shim and "<ai-wrap-handoff" in cline_shim
    assert cursor_shim.startswith("---\ndescription:") and MANAGED_MARKER in cursor_shim

    exclude_text = (git_repo / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    assert ".claude/CLAUDE.local.md" in exclude_text
    assert ".cursor/rules/ai-wrap.mdc" in exclude_text
    assert ".clinerules/ai-wrap.md" in exclude_text

    # Re-running is idempotent and leaves git status untracked files clean of shims
    res2 = sync_ide_shims(git_repo)
    assert res2["excluded"] is False
    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=git_repo, capture_output=True, text=True, check=True
    ).stdout
    assert "CLAUDE.local.md" not in status and "ai-wrap.mdc" not in status

    # Unmanaged file cannot be clobbered without force=True
    copilot = git_repo / ".github" / "copilot-instructions.md"
    copilot.parent.mkdir(parents=True, exist_ok=True)
    copilot.write_text("# Human rules\n", encoding="utf-8")
    with pytest.raises(IdeSyncError, match="unmanaged"):
        sync_ide_shims(git_repo, targets=["copilot"])

    # clean leaves unmanaged file untouched while deleting managed ones
    cleaned = clean_ide_shims(git_repo)
    assert set(cleaned["removed"]) == {".claude/CLAUDE.local.md", ".cursor/rules/ai-wrap.mdc", ".clinerules/ai-wrap.md"}
    assert cleaned["skipped"] == [".github/copilot-instructions.md"]
    assert copilot.exists()

    # Unknown target fails cleanly
    with pytest.raises(IdeSyncError, match="Unknown IDE shim target"):
        sync_ide_shims(git_repo, targets=["nope"])


def test_sync_ide_cli_roundtrip(git_repo: Path) -> None:
    init_context(git_repo)
    wrote = runner.invoke(app, ["sync-ide", "--path", str(git_repo), "--target", "claude"])
    assert wrote.exit_code == 0, wrote.output
    assert (git_repo / ".claude" / "CLAUDE.local.md").is_file()

    cleaned = runner.invoke(app, ["sync-ide", "--path", str(git_repo), "--clean"])
    assert cleaned.exit_code == 0, cleaned.output
    assert not (git_repo / ".claude" / "CLAUDE.local.md").exists()

    bad = runner.invoke(app, ["sync-ide", "--path", str(git_repo), "--target", "bad"])
    assert bad.exit_code == 1


def test_legacy_clinerules_file_guard_and_refresh_existing(git_repo: Path) -> None:
    from aiorch.state.ide_sync import refresh_existing_shims
    from aiorch.state.store import load_state, save_state

    init_context(git_repo)
    sync_ide_shims(git_repo, targets=["claude"])
    state = load_state(git_repo)
    state.current_objective = "Updated via save_state"
    save_state(git_repo, state)
    assert "Updated via save_state" in (git_repo / ".claude" / "CLAUDE.local.md").read_text(encoding="utf-8")
    assert not (git_repo / ".cursor" / "rules" / "ai-wrap.mdc").exists()

    (git_repo / ".clinerules").write_text("# legacy single file\n", encoding="utf-8")
    with pytest.raises(IdeSyncError, match="Legacy single-file"):
        sync_ide_shims(git_repo, targets=["cline"])
    assert refresh_existing_shims(git_repo) == [".claude/CLAUDE.local.md"]


def test_ensure_default_shims_bootstraps_and_respects_unmanaged(git_repo: Path) -> None:
    from aiorch.state.ide_sync import ensure_default_shims

    init_context(git_repo)
    sync_ide_shims(git_repo, targets=["claude"])
    cursor = git_repo / ".cursor" / "rules" / "ai-wrap.mdc"
    cursor.parent.mkdir(parents=True)
    cursor.write_text("# my own rules\n", encoding="utf-8")

    synced = ensure_default_shims(git_repo)
    assert ".clinerules/ai-wrap.md" in synced
    assert ".claude/CLAUDE.local.md" in synced
    assert ".cursor/rules/ai-wrap.mdc" not in synced
    assert cursor.read_text(encoding="utf-8") == "# my own rules\n"
    exclude_text = (git_repo / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    assert ".clinerules/ai-wrap.md" in exclude_text

    # Legacy single-file .clinerules is skipped without raising.
    (git_repo / ".clinerules" / "ai-wrap.md").unlink()
    (git_repo / ".clinerules").rmdir()
    (git_repo / ".clinerules").write_text("# legacy\n", encoding="utf-8")
    assert ".clinerules/ai-wrap.md" not in ensure_default_shims(git_repo)


def test_agents_md_is_opt_in_managed_and_git_excluded(git_repo: Path) -> None:
    from aiorch.state.ide_sync import DEFAULT_TARGETS, SHIM_TARGETS

    assert SHIM_TARGETS["agents"] == "AGENTS.md"
    assert "agents" not in DEFAULT_TARGETS

    init_context(git_repo)
    default_res = sync_ide_shims(git_repo)
    assert "AGENTS.md" not in default_res["written"]
    assert not (git_repo / "AGENTS.md").exists()

    res = sync_ide_shims(git_repo, targets=["agents"])
    assert res["written"] == ["AGENTS.md"]
    agents = git_repo / "AGENTS.md"
    assert MANAGED_MARKER in agents.read_text(encoding="utf-8")
    exclude_text = (git_repo / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    assert "AGENTS.md" in exclude_text
    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=git_repo, capture_output=True, text=True, check=True
    ).stdout
    assert "AGENTS.md" not in status


def test_agents_md_unmanaged_file_requires_force_and_survives_clean(git_repo: Path) -> None:
    init_context(git_repo)
    agents = git_repo / "AGENTS.md"
    agents.write_text("# Hand-written agent rules\n", encoding="utf-8")

    with pytest.raises(IdeSyncError, match="unmanaged"):
        sync_ide_shims(git_repo, targets=["agents"])
    assert agents.read_text(encoding="utf-8") == "# Hand-written agent rules\n"

    cleaned = clean_ide_shims(git_repo, targets=["agents"])
    assert cleaned["removed"] == []
    assert cleaned["skipped"] == ["AGENTS.md"]
    assert agents.exists()

    forced = sync_ide_shims(git_repo, targets=["agents"], force=True)
    assert forced["written"] == ["AGENTS.md"]
    assert MANAGED_MARKER in agents.read_text(encoding="utf-8")

    cleaned2 = clean_ide_shims(git_repo, targets=["agents"])
    assert cleaned2["removed"] == ["AGENTS.md"]
    assert not agents.exists()


def test_ensure_default_shims_never_creates_or_clobbers_agents_md(git_repo: Path) -> None:
    from aiorch.state.ide_sync import ensure_default_shims

    init_context(git_repo)
    assert "AGENTS.md" not in ensure_default_shims(git_repo)
    assert not (git_repo / "AGENTS.md").exists()

    agents = git_repo / "AGENTS.md"
    agents.write_text("# mine\n", encoding="utf-8")
    assert "AGENTS.md" not in ensure_default_shims(git_repo)
    assert agents.read_text(encoding="utf-8") == "# mine\n"

    agents.unlink()
    sync_ide_shims(git_repo, targets=["agents"])
    assert "AGENTS.md" in ensure_default_shims(git_repo)


def test_stop_hook_refreshes_managed_agents_md_only(git_repo: Path) -> None:
    from aiorch.hooks import _maybe_refresh_shims, handle_stop

    init_context(git_repo, name="agents-repo")
    subprocess.run(["git", "add", "."], cwd=git_repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "add ai-context"], cwd=git_repo, check=True, capture_output=True)

    # Unmanaged AGENTS.md is ignored by the stop hook even when git has drifted.
    agents = git_repo / "AGENTS.md"
    agents.write_text("# mine\n", encoding="utf-8")
    assert _maybe_refresh_shims(git_repo) is False
    assert agents.read_text(encoding="utf-8") == "# mine\n"
    agents.unlink()

    sync_ide_shims(git_repo, targets=["agents"])
    (git_repo / "new_file.py").write_text("x = 1\n", encoding="utf-8")
    assert handle_stop({"cwd": str(git_repo)}) == {}
    text = agents.read_text(encoding="utf-8")
    assert MANAGED_MARKER in text
    assert "new_file.py" in text


def test_context_budget_measures_agents_shim(git_repo: Path) -> None:
    from aiorch.state.context_budget import analyze_context_budget

    init_context(git_repo)
    sync_ide_shims(git_repo, targets=["agents"], git_exclude=False)
    rep = analyze_context_budget(git_repo, window_tokens=2000)
    assert "ide_shim:agents" in {i["category"] for i in rep["items"]}


def test_hooks_shim_candidates_match_shim_targets() -> None:
    from aiorch import hooks
    from aiorch.state.ide_sync import SHIM_TARGETS

    assert set(SHIM_TARGETS.values()) == {path for path, _ in hooks._SHIM_CANDIDATES}


def test_sync_ide_shims_injects_warm_context_into_cline_only(git_repo: Path) -> None:
    from aiorch.state.store import load_state, save_state

    init_context(git_repo)
    (git_repo / "app.py").write_text("def cline_target() -> str:\n    return 'ok'\n", encoding="utf-8")
    state = load_state(git_repo)
    save_state(git_repo, state, trigger="update")

    sync_ide_shims(git_repo, targets=["cline", "claude"])
    cline_text = (git_repo / ".clinerules" / "ai-wrap.md").read_text(encoding="utf-8")
    claude_text = (git_repo / ".claude" / "CLAUDE.local.md").read_text(encoding="utf-8")
    assert "def cline_target() -> str [L1-2]" in cline_text
    assert len(cline_text) <= 4900  # brief <= 4400 plus short shim header
    assert "def cline_target()" not in claude_text


def test_warm_brief_total_cap_and_resume_mcp_prompt_integration(git_repo: Path) -> None:
    import json

    from aiorch.mcp.tools import build_server
    from aiorch.state.brief import WARM_BRIEF_TOTAL_CAP, build_handoff_prompt
    from aiorch.state.store import load_state, save_state
    from aiorch.telemetry.db import set_runtime_state

    init_context(git_repo)
    (git_repo / "app.py").write_text("def resume_symbol() -> int:\n    return 42\n", encoding="utf-8")
    set_runtime_state(
        git_repo,
        "last_verification",
        json.dumps(
            {
                "check": "tests",
                "ok": False,
                "returncode": 1,
                "duration_ms": 11,
                "ts": "2026-12-11T18:00:00+00:00",
                "capture_path": ".ai-context/local/logs/captures/tier0-2.log",
                "excerpt": "FAILED tests/test_app.py::test_x",
            }
        ),
    )
    state = load_state(git_repo)
    state.current_objective = "Verify warm resume"
    save_state(git_repo, state, trigger="update")

    # 1. MCP prompt handoff_brief, app_prepare_resume, and CLI resume all include warm symbols & capture metadata
    srv = build_server(git_repo)
    prompt_res = srv.handle_message(
        {"jsonrpc": "2.0", "id": 1, "method": "prompts/get", "params": {"name": "handoff_brief"}}
    )
    prompt_text = prompt_res["result"]["messages"][0]["content"]["text"]
    assert "def resume_symbol() -> int [L1-2]" in prompt_text
    assert "| capture: .ai-context/local/logs/captures/tier0-2.log" in prompt_text
    assert "| excerpt: FAILED tests/test_app.py::test_x" in prompt_text

    prep = srv.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "app_prepare_resume", "arguments": {}},
        }
    )
    assert "def resume_symbol() -> int [L1-2]" in prep["result"]["structuredContent"]["resume_brief"]

    cli_res = runner.invoke(app, ["resume", "--path", str(git_repo), "--json"])
    assert cli_res.exit_code == 0, cli_res.output
    assert "def resume_symbol() -> int [L1-2]" in json.loads(cli_res.output)["brief"]

    # 2. Oversized objective + warm context stays strictly within WARM_BRIEF_TOTAL_CAP (4400)
    state = load_state(git_repo)
    state.current_objective = "z" * 4000
    save_state(git_repo, state, trigger="update")
    capped = build_handoff_prompt(git_repo, include_warm=True)
    assert len(capped) <= WARM_BRIEF_TOTAL_CAP
    assert "Warm mid-feature context:" in capped


def test_sync_cline_refreshes_warm_context_and_flags_live_branch_mismatch(git_repo: Path) -> None:
    from aiorch.state.brief import build_handoff_prompt
    from aiorch.state.store import load_state, save_state
    from tests.conftest import run_git

    init_context(git_repo, name="branch-sync")
    run_git(git_repo, "add", ".")
    run_git(git_repo, "commit", "-m", "init")
    state = load_state(git_repo)
    orig_branch = state.branch
    save_state(git_repo, state, trigger="update")

    # Dirty edit after save_state + switch branch without running handoff update
    run_git(git_repo, "checkout", "-b", "feat/live-branch")
    (git_repo / "live_edit.py").write_text("def live_fn() -> int:\n    return 7\n", encoding="utf-8")

    sync_ide_shims(git_repo, targets=["cline"])
    cline_text = (git_repo / ".clinerules" / "ai-wrap.md").read_text(encoding="utf-8")
    assert "def live_fn() -> int [L1-2]" in cline_text
    assert f"Live branch: feat/live-branch (handoff recorded {orig_branch})" in build_handoff_prompt(git_repo)


def test_sync_ide_excludes_before_rendering_so_cline_sees_clean_working_tree(git_repo: Path) -> None:
    from tests.conftest import run_git

    init_context(git_repo, name="clean-exclude")
    run_git(git_repo, "add", ".ai-context", ".gitignore")
    run_git(git_repo, "commit", "-m", "commit context")

    sync_ide_shims(git_repo)
    cline_text = (git_repo / ".clinerules" / "ai-wrap.md").read_text(encoding="utf-8")
    assert "?? .claude/" not in cline_text
    assert "?? .cursor/" not in cline_text
    assert "?? .clinerules/" not in cline_text
