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
