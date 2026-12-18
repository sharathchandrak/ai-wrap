"""Handoff writers under concurrent use: each keeps the other's edits, commits are recorded once, lock scope."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

import aiorch.cli
import aiorch.cli_monitors
import aiorch.compress.service
import aiorch.mcp.tools
import aiorch.state.archive
import aiorch.state.store
from aiorch.cli import app
from aiorch.compress.service import CompressionOutcome
from aiorch.config import file_lock
from aiorch.mcp.tools import _update_handoff
from aiorch.state.archive import ARCHIVE_DIR, COMPLETED_STEPS_ARCHIVE_FILE, archive_completed_steps
from aiorch.state.schema import CompletedStep
from aiorch.state.store import context_dir, handoff_path, load_state, render_handoff, save_state, state_path
from tests.conftest import run_git
from tests.interleave import GIT_REFRESH, finish, run_writer_during

runner = CliRunner()

MERGE_NOTE = "Another session updated the handoff while this command ran; its changes were kept."
NESTED_ERROR = "nested .ai-context update (internal error)"


def _overlap_note(fields: str) -> str:
    return f"Note: another session also changed {fields} while this command ran; your value was saved."


def _init(repo: Path) -> None:
    assert runner.invoke(app, ["init", "--path", str(repo)]).exit_code == 0
    run_git(repo, "add", ".")
    run_git(repo, "commit", "-m", "chore: add context")
    result = runner.invoke(app, ["handoff", "update", "--path", str(repo), "--yes"])
    assert result.exit_code == 0, result.output


def _commit(repo: Path, subject: str) -> None:
    (repo / "app.py").write_text(f"print({subject!r})\n", encoding="utf-8")
    run_git(repo, "commit", "-am", subject)


def _lines(output: str) -> list[str]:
    return [line.strip() for line in output.splitlines()]


def _flat(output: str) -> str:
    return " ".join(output.split())


class _Tty:
    """Stands in for an interactive stdin."""

    def isatty(self) -> bool:
        return True


def _run_update_interactively(
    monkeypatch: pytest.MonkeyPatch,
    repo: Path,
    during_first_prompt,
    answers: dict[str, str] | None = None,
    objective: str | None = None,
) -> None:
    """Call `handoff update` as an interactive session; each prompt returns its default unless `answers` names it."""
    prompts: list[str] = []

    def prompt(text: str, default: str | None = None, **_kwargs: object) -> str:
        prompts.append(text)
        if len(prompts) == 1:
            during_first_prompt()
        return (answers or {}).get(text, default)

    monkeypatch.setattr("sys.stdin", _Tty())
    monkeypatch.setattr("aiorch.cli.typer.prompt", prompt)
    monkeypatch.setattr("aiorch.cli.typer.confirm", lambda *_args, **_kwargs: True)
    aiorch.cli.handoff_update(
        path=repo,
        objective=objective,
        next_action=None,
        guardrail=None,
        add_guardrail=None,
        clear_guardrails=False,
        working_set=None,
        clear_working_set=False,
        issue=None,
        add_issue=None,
        clear_issues=False,
        yes=False,
        no_commits=False,
    )
    assert prompts == ["Current objective", "Immediate next action"]


# --- two writers ------------------------------------------------------------------------------------------------


def test_cli_update_keeps_concurrent_agent_edit(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _init(git_repo)
    second = run_writer_during(
        monkeypatch, lambda: _update_handoff(git_repo, {"append_known_issues": ["agent issue"]}), GIT_REFRESH
    )
    result = runner.invoke(app, ["handoff", "update", "--path", str(git_repo), "--yes", "-o", "cli objective"])
    assert result.exit_code == 0, result.output
    finish(second)
    state = load_state(git_repo)
    assert state.current_objective == "cli objective"
    assert state.known_issues == ["agent issue"]


def test_two_agent_updates_keep_both_edits(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _init(git_repo)
    second = run_writer_during(
        monkeypatch, lambda: _update_handoff(git_repo, {"next_action": "agent B next"}), GIT_REFRESH
    )
    _update_handoff(git_repo, {"objective": "agent A objective"})
    finish(second)
    state = load_state(git_repo)
    assert state.current_objective == "agent A objective"
    assert state.next_action == "agent B next"


def test_generate_keeps_edit_made_during_generation(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _init(git_repo)
    (git_repo / "app.py").write_text("print('changed')\n", encoding="utf-8")
    second = run_writer_during(
        monkeypatch,
        lambda: _update_handoff(git_repo, {"objective": "agent objective", "append_known_issues": ["agent issue"]}),
        [(aiorch.cli, "run_diff_compression")],
    )
    result = runner.invoke(app, ["handoff", "generate", "--path", str(git_repo), "--yes", "--deterministic"])
    assert result.exit_code == 0, result.output
    finish(second)
    state = load_state(git_repo)
    assert state.ai_brief
    assert state.current_objective == "agent objective"
    assert state.known_issues == ["agent issue"]
    assert MERGE_NOTE in _lines(result.output)


def test_commit_generate_update_records_each_commit_once(git_repo: Path) -> None:
    _init(git_repo)
    _commit(git_repo, "feat: work 1")
    _commit(git_repo, "feat: work 2")
    generated = runner.invoke(
        app, ["handoff", "generate", "--path", str(git_repo), "--yes", "--deterministic", "--ref", "HEAD~2..HEAD"]
    )
    assert generated.exit_code == 0, generated.output
    updated = runner.invoke(app, ["handoff", "update", "--path", str(git_repo), "--yes"])
    assert updated.exit_code == 0, updated.output
    state = load_state(git_repo)
    subjects = [step.description for step in state.completed_steps]
    assert subjects.count("feat: work 1") == 1
    assert subjects.count("feat: work 2") == 1
    assert state.ai_brief
    assert "2 new commit(s) added to completed steps" in _flat(generated.output)
    assert "0 commit(s) appended" in _flat(updated.output)


def test_interactive_update_keeps_agent_edit_to_untouched_field(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _init(git_repo)
    _update_handoff(git_repo, {"objective": "old objective", "next_action": "old next"})
    capsys.readouterr()
    _run_update_interactively(monkeypatch, git_repo, lambda: _update_handoff(git_repo, {"next_action": "agent next"}))
    state = load_state(git_repo)
    assert state.next_action == "agent next"
    assert state.current_objective == "old objective"
    out = capsys.readouterr().out
    assert MERGE_NOTE in _lines(out)
    assert "Note:" not in out


@pytest.mark.parametrize("caller", ["cli_resume", "mcp_prepare_resume", "resume_distill"])
def test_resume_refresh_keeps_concurrent_edit(git_repo: Path, monkeypatch: pytest.MonkeyPatch, caller: str) -> None:
    _init(git_repo)

    def agent_edit() -> None:
        _update_handoff(git_repo, {"next_action": "agent next"})

    warnings: list[str] = []
    if caller == "cli_resume":
        second = run_writer_during(monkeypatch, agent_edit, GIT_REFRESH)
        aiorch.cli_monitors._sync_for_resume(git_repo, distill=False, warnings=warnings, as_json=True)
    elif caller == "mcp_prepare_resume":
        second = run_writer_during(monkeypatch, agent_edit, GIT_REFRESH)
        aiorch.mcp.tools._app_prepare_resume(git_repo, {})
    else:
        outcome = CompressionOutcome(compact_brief="Fixed brief for the resume test")
        monkeypatch.setattr("aiorch.compress.diff_compressor.run_diff_compression", lambda *_a, **_k: outcome)
        second = run_writer_during(monkeypatch, agent_edit, [(aiorch.compress.service, "render_handoff_brief")])
        aiorch.cli_monitors._maybe_distill_diff(git_repo, warnings, as_json=True)
    finish(second)
    assert warnings == []
    state = load_state(git_repo)
    assert state.next_action == "agent next"
    if caller == "resume_distill":
        assert state.ai_brief == "Fixed brief for the resume test"


def test_archive_steps_keeps_concurrent_update(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _init(git_repo)
    state = load_state(git_repo)
    state.completed_steps = [CompletedStep(description=f"step {i}", commit=f"{i:07x}") for i in range(1, 5)]
    save_state(git_repo, state)
    _commit(git_repo, "feat: recorded by the other writer")  # the other writer's git refresh adds this step
    second = run_writer_during(
        monkeypatch,
        lambda: _update_handoff(git_repo, {"append_known_issues": ["agent issue"]}),
        [(aiorch.state.archive, "_merge_step_lines")],
    )
    report = archive_completed_steps(git_repo, keep=1)
    finish(second)
    assert report["archived_count"] == 3
    assert report["kept_count"] == 1
    state = load_state(git_repo)
    assert state.known_issues == ["agent issue"]
    assert [step.description for step in state.completed_steps] == ["step 4", "feat: recorded by the other writer"]
    archived = (context_dir(git_repo) / ARCHIVE_DIR / COMPLETED_STEPS_ARCHIVE_FILE).read_text(encoding="utf-8")
    for i in range(1, 4):
        assert f"- [x] step {i} (`{i:07x}`)" in archived
    assert "step 4" not in archived


def test_interactive_update_notes_overlapping_edit(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _init(git_repo)
    _update_handoff(git_repo, {"objective": "old objective", "next_action": "old next"})
    capsys.readouterr()
    _run_update_interactively(
        monkeypatch,
        git_repo,
        lambda: _update_handoff(git_repo, {"objective": "agent objective"}),
        answers={"Current objective": "user objective"},
    )
    state = load_state(git_repo)
    assert state.current_objective == "user objective"
    assert state.next_action == "old next"
    out = capsys.readouterr().out
    assert _overlap_note("objective") in _lines(out)
    assert MERGE_NOTE not in out


# --- lock scope and nested use ----------------------------------------------------------------------------------


@pytest.mark.parametrize("writer", ["update_handoff", "save_state"])
def test_follow_up_refresh_runs_after_state_lock_released(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch, writer: str
) -> None:
    _init(git_repo)
    lock_path = context_dir(git_repo) / "local" / "state.lock"
    seen: dict[str, object] = {}
    threads: list[threading.Thread] = []

    def take_lock() -> None:
        with file_lock(lock_path):
            seen["got_lock"] = True

    def refresh_warm_context(_root: Path, force: bool = False) -> None:
        thread = threading.Thread(target=take_lock, daemon=True)
        threads.append(thread)
        thread.start()
        thread.join(timeout=2)
        seen.setdefault("within_2s", seen.get("got_lock", False))

    monkeypatch.setattr("aiorch.state.warm_context.refresh_warm_context", refresh_warm_context)
    if writer == "update_handoff":
        _update_handoff(git_repo, {"objective": "x"})
    else:
        save_state(git_repo, load_state(git_repo))
    for thread in threads:
        thread.join(timeout=15)
    assert threads, "the warm-context refresh did not run"
    assert seen["within_2s"] is True, "another thread could not take the state lock during the follow-up refresh"


def test_nested_state_update_fails_fast(git_repo: Path) -> None:
    from aiorch.state.store import StateError, update_state

    _init(git_repo)
    seen: dict[str, object] = {}

    def save_inside(state) -> None:
        save_state(git_repo, state)

    def set_objective(state) -> None:
        state.current_objective = "after nested"

    def nested() -> None:
        started = time.monotonic()
        try:
            update_state(git_repo, save_inside, refresh_git=False)
        except StateError as exc:
            seen["error"] = str(exc)
        except BaseException as exc:  # reported by the asserts below
            seen["other"] = repr(exc)
        seen["elapsed"] = time.monotonic() - started
        update_state(git_repo, set_objective, refresh_git=False)  # same thread: the guard was cleared
        seen["after"] = True

    thread = threading.Thread(target=nested, daemon=True)
    thread.start()
    thread.join(timeout=15)
    assert not thread.is_alive(), "nested update_state waited on its own lock"
    assert seen.get("error") == NESTED_ERROR, seen
    assert seen["elapsed"] < 5, seen
    assert seen.get("after") is True, seen
    assert load_state(git_repo).current_objective == "after nested"


def test_failed_change_writes_nothing_and_releases_lock(git_repo: Path) -> None:
    from aiorch.state.store import update_state

    _init(git_repo)
    files = (state_path(git_repo), handoff_path(git_repo))
    before = [path.read_bytes() for path in files]

    def failing_change(state) -> None:
        state.current_objective = "never saved"
        raise ValueError("change failed")

    with pytest.raises(ValueError, match="change failed"):
        update_state(git_repo, failing_change)
    assert [path.read_bytes() for path in files] == before
    for args in ({}, {"no_commits": True}, {"objective": "x", "known_issues": "not a list"}):
        with pytest.raises(ValueError):
            _update_handoff(git_repo, args)
        assert [path.read_bytes() for path in files] == before, args

    def set_objective(value: str):
        def change(state) -> None:
            state.current_objective = value

        return change

    other: dict[str, object] = {}

    def from_other_thread() -> None:
        started = time.monotonic()
        update_state(git_repo, set_objective("other thread"), refresh_git=False)
        other["elapsed"] = time.monotonic() - started

    thread = threading.Thread(target=from_other_thread, daemon=True)
    thread.start()
    thread.join(timeout=15)
    assert not thread.is_alive() and other["elapsed"] < 5, other
    update_state(git_repo, set_objective("same thread"), refresh_git=False)
    assert load_state(git_repo).current_objective == "same thread"


# --- guards (unchanged behaviour) -------------------------------------------------------------------------------


def test_update_without_commits_skips_them_and_moves_head(git_repo: Path) -> None:
    _init(git_repo)
    _commit(git_repo, "feat: skipped by cli")
    result = runner.invoke(app, ["handoff", "update", "--path", str(git_repo), "--yes", "--no-commits"])
    assert result.exit_code == 0, result.output
    state = load_state(git_repo)
    assert "feat: skipped by cli" not in [step.description for step in state.completed_steps]
    assert state.head_sha == run_git(git_repo, "rev-parse", "HEAD").strip()

    _commit(git_repo, "feat: skipped by agent")
    payload = _update_handoff(git_repo, {"objective": "agent", "no_commits": True})
    assert '"commits_appended": 0' in payload
    state = load_state(git_repo)
    subjects = [step.description for step in state.completed_steps]
    assert "feat: skipped by agent" not in subjects
    assert "feat: skipped by cli" not in subjects
    assert state.head_sha == run_git(git_repo, "rev-parse", "HEAD").strip()


def test_interrupted_paired_write_is_repaired_by_next_update(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _init(git_repo)
    real_write = aiorch.state.store._atomic_write
    failures: list[Path] = []

    def write_failing_once(path: Path, text: str) -> None:
        if path.name == "HANDOFF.md" and not failures:
            failures.append(path)
            raise OSError("disk full")
        real_write(path, text)

    monkeypatch.setattr(aiorch.state.store, "_atomic_write", write_failing_once)
    with pytest.raises(OSError, match="disk full"):
        _update_handoff(git_repo, {"objective": "written before the failure"})
    assert failures
    result = runner.invoke(app, ["handoff", "update", "--path", str(git_repo), "--yes"])
    assert result.exit_code == 0, result.output
    assert handoff_path(git_repo).read_text(encoding="utf-8") == render_handoff(load_state(git_repo))


# --- interactive answers, overlap notes, timestamps -------------------------------------------------------------


def test_interactive_update_saves_objective_given_by_flag(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _init(git_repo)
    _update_handoff(git_repo, {"objective": "old objective"})
    _run_update_interactively(monkeypatch, git_repo, lambda: None, objective="objective from the flag")
    assert load_state(git_repo).current_objective == "objective from the flag"


@pytest.mark.parametrize(
    ("flag", "agent_args", "label"),
    [
        ("--guardrail", {"guardrails": ["agent guardrail"]}, "guardrails"),
        ("--issue", {"known_issues": ["agent issue"]}, "known issues"),
    ],
)
def test_replaced_list_notes_overlapping_edit(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch, flag: str, agent_args: dict, label: str
) -> None:
    _init(git_repo)
    # The agent saves its change after the command read the state and before the command takes the lock.
    second = run_writer_during(
        monkeypatch, lambda: _update_handoff(git_repo, agent_args), [(aiorch.cli, "_value_to_set")]
    )
    result = runner.invoke(app, ["handoff", "update", "--path", str(git_repo), "--yes", flag, "my value"])
    assert result.exit_code == 0, result.output
    finish(second)
    assert _overlap_note(label) in _flat(result.output)
    state = load_state(git_repo)
    assert (state.guardrails if flag == "--guardrail" else state.known_issues) == ["my value"]


def test_update_without_git_refresh_still_bumps_updated_at(git_repo: Path) -> None:
    from aiorch.state.store import update_state

    _init(git_repo)
    before = load_state(git_repo).updated_at
    time.sleep(0.05)
    update_state(git_repo, lambda state: setattr(state, "current_objective", "x"), refresh_git=False)
    assert load_state(git_repo).updated_at > before


def test_archive_plan_keeps_all_steps_when_fewer_than_keep() -> None:
    from aiorch.state.archive import _plan_steps_archive
    from aiorch.state.schema import ProjectIdentity, SessionState

    state = SessionState(project=ProjectIdentity(name="demo"))
    state.completed_steps = [CompletedStep(description=f"step {i}") for i in range(3)]
    _text, to_keep, plan = _plan_steps_archive(state, Path("unused-archive.md"), 5, dry_run=False)
    assert plan["archived_count"] == 0
    assert [s.description for s in to_keep] == ["step 0", "step 1", "step 2"]


def test_archive_splits_steps_saved_after_its_first_read(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _init(git_repo)
    state = load_state(git_repo)
    state.completed_steps = [CompletedStep(description=f"step {i}", commit=f"{i:07x}") for i in range(1, 5)]
    save_state(git_repo, state)
    _commit(git_repo, "feat: saved before the archive lock")
    # The other writer runs (and saves its extra step) when the archive has read the state but not yet locked it.
    second = run_writer_during(
        monkeypatch,
        lambda: _update_handoff(git_repo, {"append_known_issues": ["agent issue"]}),
        [(aiorch.state.archive, "render_handoff")],
    )
    report = archive_completed_steps(git_repo, keep=1)
    finish(second)
    assert report["archived_count"] == 4
    state = load_state(git_repo)
    assert [step.description for step in state.completed_steps] == ["feat: saved before the archive lock"]
    assert state.known_issues == ["agent issue"]
    archived = (context_dir(git_repo) / ARCHIVE_DIR / COMPLETED_STEPS_ARCHIVE_FILE).read_text(encoding="utf-8")
    for i in range(1, 5):
        assert f"- [x] step {i} (`{i:07x}`)" in archived


def test_distill_keeps_edit_made_just_before_the_write(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _init(git_repo)
    outcome = CompressionOutcome(compact_brief="Fixed brief for the resume test")
    monkeypatch.setattr("aiorch.compress.diff_compressor.run_diff_compression", lambda *_a, **_k: outcome)
    second = run_writer_during(monkeypatch, lambda: _update_handoff(git_repo, {"next_action": "agent next"}), [])

    def start_after(real):
        def read_then_start_other_writer(*args, **kwargs):
            out = real(*args, **kwargs)
            if threading.current_thread() is not second.thread:
                second.start_once()  # the other writer saves right after this writer read the state
            return out

        return read_then_start_other_writer

    for name in ("load_state", "_read_state"):
        monkeypatch.setattr(aiorch.state.store, name, start_after(getattr(aiorch.state.store, name)))
    warnings: list[str] = []
    aiorch.cli_monitors._maybe_distill_diff(git_repo, warnings, as_json=True)
    finish(second)
    assert warnings == []
    state = load_state(git_repo)
    assert state.ai_brief == "Fixed brief for the resume test"
    assert state.next_action == "agent next"


# --- IDE shims follow the newest saved state ---------------------------------------------------------------------


def test_slow_shim_render_does_not_leave_older_state_in_shims(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import aiorch.state.ide_sync as ide_sync

    _init(git_repo)
    ide_sync.sync_ide_shims(git_repo, targets=["claude"])
    shim = git_repo / ".claude" / "CLAUDE.local.md"
    real_prompt = ide_sync.build_handoff_prompt
    first_render = threading.Event()
    second_done = threading.Event()

    def slow_prompt(root: Path, **kwargs: object) -> str:
        text = real_prompt(root, **kwargs)
        if not first_render.is_set():
            first_render.set()  # this writer has read its state; the other one saves and refreshes before it writes
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                try:
                    if load_state(root).current_objective == "objective from B":
                        break
                except Exception:  # the file is being replaced
                    pass
                time.sleep(0.05)
            second_done.wait(timeout=3)  # without the shim lock the other writer is done by now
        return text

    monkeypatch.setattr(ide_sync, "build_handoff_prompt", slow_prompt)
    first = threading.Thread(target=lambda: _update_handoff(git_repo, {"objective": "objective from A"}))
    second = threading.Thread(
        target=lambda: (_update_handoff(git_repo, {"objective": "objective from B"}), second_done.set())
    )
    first.start()
    assert first_render.wait(timeout=30)
    second.start()
    second.join(timeout=60)
    first.join(timeout=60)
    assert not first.is_alive() and not second.is_alive()
    assert load_state(git_repo).current_objective == "objective from B"
    assert "objective from B" in shim.read_text(encoding="utf-8")
    assert "objective from A" not in shim.read_text(encoding="utf-8")


@pytest.mark.parametrize("caller", ["cli_resume", "mcp_prepare_resume"])
def test_resume_creates_default_shims_under_shim_lock(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch, caller: str
) -> None:
    from aiorch.state.store import shim_lock

    _init(git_repo)
    held: list[bool] = []

    def probe(root: Path, **_kwargs: object) -> list[str]:
        def take() -> None:
            with shim_lock(root):
                pass

        thread = threading.Thread(target=take, daemon=True)
        thread.start()
        thread.join(timeout=0.5)
        held.append(thread.is_alive())
        return []

    monkeypatch.setattr(aiorch.cli_monitors, "ensure_default_shims", probe)
    monkeypatch.setattr(aiorch.mcp.tools, "ensure_default_shims", probe)
    if caller == "cli_resume":
        aiorch.cli_monitors._sync_for_resume(git_repo, distill=False, warnings=[], as_json=True)
    else:
        aiorch.mcp.tools._app_prepare_resume(git_repo, {})
    assert held == [True]


# --- commit recording edge cases --------------------------------------------------------------------------------


def _fresh_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "fresh"
    repo.mkdir()
    run_git(repo, "init", "-b", "main")
    return repo


def _commit_file(repo: Path, subject: str) -> None:
    (repo / "work.txt").write_text(subject + "\n", encoding="utf-8")
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-m", subject)


def test_commits_made_after_init_in_empty_repo_are_recorded_once(tmp_path: Path) -> None:
    repo = _fresh_repo(tmp_path)
    assert runner.invoke(app, ["init", "--path", str(repo)]).exit_code == 0
    assert load_state(repo).head_sha is None
    _commit_file(repo, "feat: h1")
    _commit_file(repo, "feat: h2")
    for _ in range(2):
        result = runner.invoke(app, ["handoff", "update", "--path", str(repo), "--yes"])
        assert result.exit_code == 0, result.output
        assert [step.description for step in load_state(repo).completed_steps] == ["feat: h1", "feat: h2"]


def test_init_with_history_records_head_and_lists_no_old_commits(git_repo: Path) -> None:
    assert runner.invoke(app, ["init", "--path", str(git_repo)]).exit_code == 0
    assert load_state(git_repo).head_sha == run_git(git_repo, "rev-parse", "HEAD").strip()
    result = runner.invoke(app, ["handoff", "update", "--path", str(git_repo), "--yes"])
    assert result.exit_code == 0, result.output
    assert load_state(git_repo).completed_steps == []


def test_commits_since_without_recorded_head_lists_the_newest_twenty(tmp_path: Path) -> None:
    from aiorch.state import gitinfo

    repo = _fresh_repo(tmp_path)
    for i in range(1, 23):
        _commit_file(repo, f"feat: c{i}")
    listed = [c.subject for c in gitinfo.commits_since(repo, None)]
    assert listed == [f"feat: c{i}" for i in range(3, 23)]


def test_commits_since_stops_at_the_given_head(git_repo: Path) -> None:
    from aiorch.state import gitinfo

    first = run_git(git_repo, "rev-parse", "HEAD").strip()
    _commit(git_repo, "feat: inside the range")
    tip = run_git(git_repo, "rev-parse", "HEAD").strip()
    _commit(git_repo, "feat: after the range")
    assert [c.subject for c in gitinfo.commits_since(git_repo, first, head=tip)] == ["feat: inside the range"]
    assert [c.subject for c in gitinfo.commits_since(git_repo, first)] == [
        "feat: inside the range",
        "feat: after the range",
    ]


def test_mcp_null_objective_and_next_action_count_as_not_given(git_repo: Path) -> None:
    _init(git_repo)
    _update_handoff(git_repo, {"objective": "kept objective", "next_action": "kept next"})
    payload = _update_handoff(git_repo, {"objective": None, "next_action": "new next"})
    assert '"updated": ["next_action"]' in payload
    state = load_state(git_repo)
    assert state.current_objective == "kept objective"
    assert state.next_action == "new next"
    with pytest.raises(ValueError, match="Provide at least one of"):
        _update_handoff(git_repo, {"objective": None, "next_action": None})
    assert load_state(git_repo).current_objective == "kept objective"


# --- a change that runs again after the state file changed ------------------------------------------------------


def _foreign_edit(repo: Path, change) -> None:
    """Change SESSION_STATE.json directly, without the state lock, as a writer on the other OS would."""
    state = load_state(repo)
    change(state)
    aiorch.state.store._atomic_write(state_path(repo), state.model_dump_json(indent=2) + "\n")


def test_overlap_note_is_not_repeated_when_the_change_runs_again(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _init(git_repo)
    real_flags = aiorch.cli._apply_handoff_list_flags
    calls: list[int] = []

    def flags_then_foreign_edit(state, **kwargs) -> None:
        calls.append(1)
        real_flags(state, **kwargs)
        if len(calls) == 1:
            _foreign_edit(git_repo, lambda s: s.known_issues.append("other os issue"))

    monkeypatch.setattr(aiorch.cli, "_apply_handoff_list_flags", flags_then_foreign_edit)
    second = run_writer_during(
        monkeypatch,
        lambda: _update_handoff(git_repo, {"guardrails": ["agent guardrail"]}),
        [(aiorch.cli, "_value_to_set")],
    )
    result = runner.invoke(app, ["handoff", "update", "--path", str(git_repo), "--yes", "--guardrail", "mine"])
    assert result.exit_code == 0, result.output
    finish(second)
    assert len(calls) == 2
    assert _overlap_note("guardrails") in _flat(result.output)
    state = load_state(git_repo)
    assert state.guardrails == ["mine"]
    assert state.known_issues == ["other os issue"]


def test_archive_writes_only_the_final_split_when_the_state_changed(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _init(git_repo)
    state = load_state(git_repo)
    state.completed_steps = [CompletedStep(description=f"step {i}", commit=f"{i:07x}") for i in range(1, 5)]
    save_state(git_repo, state)
    real_plan = aiorch.state.archive._plan_steps_archive
    plans: list[int] = []

    def plan_then_foreign_edit(*args, **kwargs):
        plans.append(1)
        out = real_plan(*args, **kwargs)
        if len(plans) == 1:  # a hand edit removes step 2 after this plan was made
            _foreign_edit(git_repo, lambda s: s.completed_steps.pop(1))
        return out

    monkeypatch.setattr(aiorch.state.archive, "_plan_steps_archive", plan_then_foreign_edit)
    report = archive_completed_steps(git_repo, keep=1)
    assert len(plans) == 2
    assert report["archived_count"] == 2
    assert [step.description for step in load_state(git_repo).completed_steps] == ["step 4"]
    archived = (context_dir(git_repo) / ARCHIVE_DIR / COMPLETED_STEPS_ARCHIVE_FILE).read_text(encoding="utf-8")
    assert "step 1" in archived and "step 3" in archived
    assert "step 2" not in archived
