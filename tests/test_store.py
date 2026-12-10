from __future__ import annotations

from pathlib import Path

import pytest

from aiorch.state.schema import Stack
from aiorch.state.store import (
    HANDOFF_SECTIONS,
    StateError,
    detect_stack,
    handoff_path,
    init_context,
    load_state,
    refresh_git_facts,
    save_state,
    state_path,
    validate_context,
)
from tests.conftest import run_git


def test_detect_stack(git_repo: Path, tmp_path: Path) -> None:
    assert detect_stack(git_repo) == Stack.PYTHON
    (git_repo / "package.json").write_text('{"dependencies": {"next": "15.0.0"}}', encoding="utf-8")
    assert detect_stack(git_repo) == Stack.MIXED
    ts_only = tmp_path / "ts-only"
    ts_only.mkdir()
    (ts_only / "package.json").write_text("{}", encoding="utf-8")
    assert detect_stack(ts_only) == Stack.TS_NEXT

    go_only = tmp_path / "go-only"
    go_only.mkdir()
    (go_only / "go.mod").write_text("module demo\n", encoding="utf-8")
    assert detect_stack(go_only) == Stack.GENERIC


def test_init_creates_valid_artifacts(git_repo: Path) -> None:
    result = init_context(git_repo)
    assert "ARCHITECTURE.md" in result["created"]
    assert state_path(git_repo).exists()
    state = load_state(git_repo)
    assert state.project.stack == Stack.PYTHON
    assert state.branch == "main"
    assert state.head_sha is not None
    handoff = handoff_path(git_repo).read_text(encoding="utf-8")
    for section in HANDOFF_SECTIONS:
        assert f"## {section}" in handoff
    assert ".ai-context/local/" in (git_repo / ".gitignore").read_text(encoding="utf-8")
    assert (git_repo / ".ai-context" / "local" / "cache").is_dir()
    assert validate_context(git_repo) == []


def test_init_preserves_human_owned_files(git_repo: Path) -> None:
    init_context(git_repo)
    arch = git_repo / ".ai-context" / "ARCHITECTURE.md"
    arch.write_text("# My custom architecture\n", encoding="utf-8")
    state = load_state(git_repo)
    state.current_objective = "Do not clobber me"
    save_state(git_repo, state)

    result = init_context(git_repo)
    assert "ARCHITECTURE.md" in result["kept"]
    assert arch.read_text(encoding="utf-8") == "# My custom architecture\n"
    assert load_state(git_repo).current_objective == "Do not clobber me"


def test_load_state_rejects_invalid_json(git_repo: Path) -> None:
    init_context(git_repo)
    state_path(git_repo).write_text("{not json", encoding="utf-8")
    with pytest.raises(StateError):
        load_state(git_repo)


def test_refresh_appends_new_commits(git_repo: Path) -> None:
    init_context(git_repo)
    (git_repo / "feature.py").write_text("x = 1\n", encoding="utf-8")
    run_git(git_repo, "add", ".")
    run_git(git_repo, "commit", "-m", "feat: add feature")

    state, appended = refresh_git_facts(load_state(git_repo), git_repo)
    assert appended == 1
    assert any(s.description == "feat: add feature" and s.commit for s in state.completed_steps)
    save_state(git_repo, state)
    assert "feat: add feature" in handoff_path(git_repo).read_text(encoding="utf-8")

    # Second refresh with no new commits must not duplicate steps.
    _, appended_again = refresh_git_facts(load_state(git_repo), git_repo)
    assert appended_again == 0
    assert len(load_state(git_repo).completed_steps) == 1


def test_refresh_respects_no_append(git_repo: Path) -> None:
    init_context(git_repo)
    (git_repo / "app.py").write_text("print('v2')\n", encoding="utf-8")
    run_git(git_repo, "add", "app.py")
    run_git(git_repo, "commit", "-m", "chore: change")
    state, appended = refresh_git_facts(load_state(git_repo), git_repo, append_commits=False)
    assert appended == 0
    assert state.completed_steps == []
    assert state.head_sha is not None


def test_validate_reports_missing_handoff(git_repo: Path) -> None:
    init_context(git_repo)
    handoff_path(git_repo).unlink()
    issues = validate_context(git_repo)
    assert any("HANDOFF.md" in issue for issue in issues)


def test_state_only_commits_do_not_count_as_new_work(git_repo: Path) -> None:
    """Committing .ai-context/ itself must not trigger staleness or new steps."""
    init_context(git_repo)
    run_git(git_repo, "add", ".ai-context")
    run_git(git_repo, "commit", "-m", "docs: add ai-context")
    state, appended = refresh_git_facts(load_state(git_repo), git_repo)
    assert appended == 0
    assert state.completed_steps == []
    assert state.head_sha is not None


def test_validate_reports_invalid_repo_config(git_repo: Path) -> None:
    init_context(git_repo)
    (git_repo / ".ai-context" / "config.toml").write_text("broken = [toml", encoding="utf-8")
    issues = validate_context(git_repo)
    assert any("Invalid repo config" in issue for issue in issues)


def test_auto_state_files_excluded_from_working_tree_changes(git_repo: Path) -> None:
    init_context(git_repo)
    run_git(git_repo, "add", ".")
    run_git(git_repo, "commit", "-m", "docs: add ai-context")
    handoff_path(git_repo).write_text(handoff_path(git_repo).read_text(encoding="utf-8") + "\nx\n", encoding="utf-8")
    state_path(git_repo).write_text(state_path(git_repo).read_text(encoding="utf-8") + "\n", encoding="utf-8")
    (git_repo / ".ai-context" / "ARCHITECTURE.md").write_text("# edited\n", encoding="utf-8")
    (git_repo / "app.py").write_text("print('changed')\n", encoding="utf-8")

    state, _ = refresh_git_facts(load_state(git_repo), git_repo)
    paths = {c.path for c in state.working_tree_changes}
    assert ".ai-context/HANDOFF.md" not in paths
    assert ".ai-context/SESSION_STATE.json" not in paths
    assert ".ai-context/ARCHITECTURE.md" in paths
    assert "app.py" in paths


def test_ai_brief_expires_only_on_new_code_commits(git_repo: Path) -> None:
    init_context(git_repo)
    state = load_state(git_repo)
    state.ai_brief = "STALE-BRIEF"
    save_state(git_repo, state)

    unchanged, _ = refresh_git_facts(load_state(git_repo), git_repo)
    assert unchanged.ai_brief == "STALE-BRIEF"

    run_git(git_repo, "add", ".ai-context")
    run_git(git_repo, "commit", "-m", "docs: add ai-context")
    context_only, _ = refresh_git_facts(load_state(git_repo), git_repo)
    assert context_only.ai_brief == "STALE-BRIEF"

    (git_repo / "app.py").write_text("print('v2')\n", encoding="utf-8")
    run_git(git_repo, "add", "app.py")
    run_git(git_repo, "commit", "-m", "feat: new code")
    expired, _ = refresh_git_facts(load_state(git_repo), git_repo)
    assert expired.ai_brief == ""
