"""`update_state` against a writer that does not take `state_lock` (Windows and WSL on one checkout).

The other writer is simulated by changing SESSION_STATE.json directly between this writer's read and its write.
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest

import aiorch.state.store as store
from aiorch.state.store import StateError, load_state, render_handoff, save_state, state_path, update_state
from tests.conftest import run_git


def _marker(repo: Path) -> Path:
    return store.context_dir(repo) / "local" / "state.write"


@pytest.fixture()
def repo(git_repo: Path) -> Path:
    store.init_context(git_repo)
    return git_repo


def _foreign_edit(repo: Path, issue: str) -> None:
    """Add a known issue the way a writer on the other OS would: straight to the file, without the state lock."""
    state = load_state(repo)
    state.known_issues = [*state.known_issues, issue]
    state.touch()
    store._atomic_write(state_path(repo), state.model_dump_json(indent=2) + "\n")


def test_update_redoes_change_when_file_changed_before_write(repo: Path) -> None:
    seen: list[list[str]] = []

    def mutate(state) -> None:
        seen.append(list(state.known_issues))
        if len(seen) == 1:
            _foreign_edit(repo, "other issue")
        state.current_objective = "mine"

    result = update_state(repo, mutate, refresh_git=False)
    assert seen == [[], ["other issue"]]
    state = load_state(repo)
    assert state.current_objective == "mine"
    assert state.known_issues == ["other issue"]
    assert result.changed_since_read is True
    assert store.handoff_path(repo).read_text(encoding="utf-8") == render_handoff(state)
    assert not _marker(repo).exists()


def test_update_without_other_writer_runs_change_once(repo: Path) -> None:
    calls: list[int] = []
    result = update_state(repo, lambda state: calls.append(1), refresh_git=False)
    assert calls == [1]
    assert result.changed_since_read is False


def test_update_gives_up_after_five_attempts_and_writes_nothing(repo: Path) -> None:
    calls: list[int] = []

    def mutate(state) -> None:
        calls.append(1)
        _foreign_edit(repo, f"other issue {len(calls)}")
        state.current_objective = "never saved"

    with pytest.raises(StateError, match="kept changing while saving"):
        update_state(repo, mutate, refresh_git=False)
    assert len(calls) == 5
    state = load_state(repo)
    assert state.current_objective != "never saved"
    assert state.known_issues[-1] == "other issue 5"
    assert not _marker(repo).exists()
    update_state(repo, lambda s: setattr(s, "current_objective", "after"), refresh_git=False)  # lock was released
    assert load_state(repo).current_objective == "after"


def test_before_write_runs_once_after_the_check(repo: Path) -> None:
    calls: list[tuple[list[str], bool, str]] = []
    attempts: list[int] = []

    def mutate(state) -> None:
        attempts.append(1)
        if len(attempts) == 1:
            _foreign_edit(repo, "other issue")
        state.current_objective = "mine"

    def before_write(state) -> None:
        on_disk = load_state(repo)
        calls.append((on_disk.known_issues, on_disk.current_objective == "mine", state.current_objective))
        assert _marker(repo).exists()

    update_state(repo, mutate, refresh_git=False, before_write=before_write)
    assert len(attempts) == 2
    assert calls == [(["other issue"], False, "mine")]


def test_before_write_not_run_when_update_gives_up_or_fails(repo: Path) -> None:
    calls: list[int] = []

    def always_changing(state) -> None:
        _foreign_edit(repo, "other issue")

    with pytest.raises(StateError):
        update_state(repo, always_changing, refresh_git=False, before_write=lambda s: calls.append(1))
    assert calls == []

    def failing(state) -> None:
        raise ValueError("before_write failed")

    before = state_path(repo).read_bytes()
    with pytest.raises(ValueError, match="before_write failed"):
        update_state(repo, None, refresh_git=False, before_write=failing)
    assert state_path(repo).read_bytes() == before
    assert not _marker(repo).exists()


def test_marker_removed_after_failed_write(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def failing_write(*_args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(store, "_write_state", failing_write)
    with pytest.raises(OSError, match="disk full"):
        update_state(repo, None, refresh_git=False)
    assert not _marker(repo).exists()


def test_marker_names_its_writer(repo: Path) -> None:
    seen: list[str] = []
    update_state(repo, None, refresh_git=False, before_write=lambda s: seen.append(_marker(repo).read_text("utf-8")))
    pid, os_name, stamp = seen[0].split()
    assert pid == str(os.getpid())
    assert os_name == os.name
    assert abs(float(stamp) - time.time()) < 60


def _run_in_thread(target) -> tuple[threading.Thread, dict[str, object]]:
    outcome: dict[str, object] = {}

    def run() -> None:
        try:
            outcome["result"] = target()
        except BaseException as exc:  # reported by the asserts
            outcome["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, outcome


@pytest.mark.parametrize("writer", ["update_state", "save_state"])
def test_writer_waits_while_marker_exists(repo: Path, writer: str) -> None:
    marker = _marker(repo)
    marker.write_text("1 posix 0\n", encoding="utf-8")
    now = time.time()
    os.utime(marker, (now, now))
    objective = {"update_state": "from update", "save_state": "from save"}[writer]
    if writer == "update_state":
        thread, outcome = _run_in_thread(
            lambda: update_state(repo, lambda s: setattr(s, "current_objective", objective), refresh_git=False)
        )
    else:
        changed = load_state(repo)
        changed.current_objective = objective
        thread, outcome = _run_in_thread(lambda: save_state(repo, changed))
    thread.join(timeout=0.7)
    assert load_state(repo).current_objective != objective, "the writer did not wait for the marker"
    marker.unlink()
    thread.join(timeout=15)
    assert not thread.is_alive() and "error" not in outcome, outcome
    assert load_state(repo).current_objective == objective
    assert not marker.exists()


def test_stale_marker_is_cleared(repo: Path) -> None:
    marker = _marker(repo)
    marker.write_text("1 posix 0\n", encoding="utf-8")
    old = time.time() - 120
    os.utime(marker, (old, old))
    started = time.monotonic()
    update_state(repo, lambda s: setattr(s, "current_objective", "after stale"), refresh_git=False)
    assert time.monotonic() - started < 5
    assert load_state(repo).current_objective == "after stale"
    assert not marker.exists()


def test_marker_just_under_the_stale_age_is_respected(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    marker = _marker(repo)
    marker.write_text("1 posix 0\n", encoding="utf-8")
    recent = time.time() - 10
    os.utime(marker, (recent, recent))
    monkeypatch.setattr(store, "_MARKER_WAIT_S", 0.3)
    with pytest.raises(StateError, match=r"state\.write exists"):
        update_state(repo, None, refresh_git=False)
    assert marker.exists(), "a marker held by another writer must be left alone"


def test_marker_timeout_error_names_the_file(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    marker = _marker(repo)
    marker.write_text("1 posix 0\n", encoding="utf-8")
    monkeypatch.setattr(store, "_MARKER_WAIT_S", 0.2)
    with pytest.raises(StateError) as excinfo:
        update_state(repo, lambda s: setattr(s, "current_objective", "never saved"), refresh_git=False)
    assert str(excinfo.value) == (
        "Another program is saving .ai-context (.ai-context/local/state.write exists). "
        "If no ai-wrap command is running, delete that file and try again."
    )
    assert load_state(repo).current_objective != "never saved"


def test_commit_between_head_read_and_log_is_listed_by_the_next_refresh(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (repo / "app.py").write_text("print(1)\n", encoding="utf-8")
    run_git(repo, "commit", "-am", "feat: before refresh")
    real = store.gitinfo.commits_since
    landed: list[bool] = []

    def commits_since_then_commit(cwd, sha, *args, **kwargs):
        out = real(cwd, sha, *args, **kwargs)
        if not landed:
            landed.append(True)
            (repo / "app.py").write_text("print(2)\n", encoding="utf-8")
            run_git(repo, "commit", "-am", "feat: landed during the refresh")
        return out

    monkeypatch.setattr(store.gitinfo, "commits_since", commits_since_then_commit)
    update_state(repo, None)
    monkeypatch.setattr(store.gitinfo, "commits_since", real)
    update_state(repo, None)
    subjects = [step.description for step in load_state(repo).completed_steps]
    assert subjects.count("feat: before refresh") == 1
    assert subjects.count("feat: landed during the refresh") == 1
    update_state(repo, None)
    assert [step.description for step in load_state(repo).completed_steps].count("feat: landed during the refresh") == 1


def test_commit_between_head_read_and_log_waits_for_the_next_refresh(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    update_state(repo, None)
    tip = run_git(repo, "rev-parse", "HEAD").strip()
    real = store.gitinfo.commits_since
    landed: list[bool] = []

    def commit_then_list(cwd, sha, *args, **kwargs):
        if not landed:
            landed.append(True)
            (repo / "app.py").write_text("print(3)\n", encoding="utf-8")
            run_git(repo, "commit", "-am", "feat: landed before the log")
        return real(cwd, sha, *args, **kwargs)

    monkeypatch.setattr(store.gitinfo, "commits_since", commit_then_list)
    update_state(repo, None)
    state = load_state(repo)
    assert state.head_sha == tip  # the recorded head ends where the listed range ends
    assert "feat: landed before the log" not in [step.description for step in state.completed_steps]
    update_state(repo, None)
    state = load_state(repo)
    assert [step.description for step in state.completed_steps].count("feat: landed before the log") == 1
    assert state.head_sha == run_git(repo, "rev-parse", "HEAD").strip()
