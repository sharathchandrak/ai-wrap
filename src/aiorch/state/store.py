"""Read/write ``.ai-context/`` artifacts.

``SESSION_STATE.json`` is the machine-readable source of truth for session
facts; ``HANDOFF.md`` is rendered from it (single format owner, no drift).
``ARCHITECTURE.md`` / ``DECISIONS.md`` are human-owned: ai-wrap only appends
decision entries and, on ``context archive``, moves old entries to
``.ai-context/archive/``.

Writers change the state through ``update_state``, which holds
``.ai-context/local/state.lock`` from the reload to the write, so edits made
by other sessions in the meantime are kept.
"""

from __future__ import annotations

import hashlib
import os
import random
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from typing import NamedTuple

from pydantic import ValidationError

from aiorch.config import CONTEXT_DIR, ConfigError, atomic_write_text, file_lock, load_repo_config, repo_config_path
from aiorch.state import gitinfo
from aiorch.state.schema import (
    CompletedStep,
    ProjectIdentity,
    SessionState,
    Stack,
)

STATE_FILE = "SESSION_STATE.json"
HANDOFF_FILE = "HANDOFF.md"
ARCH_FILE = "ARCHITECTURE.md"
DECISIONS_FILE = "DECISIONS.md"
LOCAL_DIR = "local"

HANDOFF_SECTIONS = [
    "Project Identity & Stack",
    "Architectural Guardrails",
    "Current Objective",
    "Completed Steps",
    "Active Working Set",
    "Known Issues & Open Decisions",
    "Immediate Next Action",
]

TIER0_PRESETS: dict[Stack, list[tuple[str, str]]] = {
    Stack.PYTHON: [
        ("Lint", "uv run ruff check ."),
        ("Format", "uv run ruff format ."),
        ("Tests", "uv run pytest"),
    ],
    Stack.TS_NEXT: [
        ("Lint", "npx eslint ."),
        ("Typecheck", "npx tsc --noEmit"),
        ("Unit tests", "npx vitest run"),
        ("E2E tests", "npx playwright test"),
    ],
    Stack.GENERIC: [
        ("Lint / Typecheck", "<add your project lint or typecheck command>"),
        ("Tests", "<add your project test command>"),
    ],
}


class StateError(RuntimeError):
    pass


class StateUpdate(NamedTuple):
    """What `update_state` saved."""

    state: SessionState
    appended: int  # new commits added to completed steps
    changed_since_read: bool  # SESSION_STATE.json changed after `expected_fingerprint` was taken


def context_dir(root: Path) -> Path:
    return root / CONTEXT_DIR


def state_path(root: Path) -> Path:
    return context_dir(root) / STATE_FILE


def handoff_path(root: Path) -> Path:
    return context_dir(root) / HANDOFF_FILE


_PY_MANIFESTS = ("pyproject.toml", "setup.py", "requirements.txt")
_MONOREPO_SKIP_DIRS = frozenset(
    {
        ".git",
        ".ai-context",
        "node_modules",
        ".venv",
        "venv",
        "dist",
        "build",
        "target",
        ".next",
        ".worktrees",
        "__pycache__",
    }
)


def _iter_visible_dirs(directory: Path) -> list[Path]:
    try:
        entries = sorted(directory.iterdir(), key=lambda p: p.name)
    except OSError:
        return []
    return [d for d in entries if not d.name.startswith(".") and d.name not in _MONOREPO_SKIP_DIRS and d.is_dir()]


def _has_nested_manifest(root: Path, filenames: tuple[str, ...]) -> bool:
    children = _iter_visible_dirs(root)
    for child in children:
        if any((child / name).is_file() for name in filenames):
            return True
    for child in children:
        for grand in _iter_visible_dirs(child):
            if any((grand / name).is_file() for name in filenames):
                return True
    return False


def detect_stack(root: Path) -> Stack:
    has_py = any((root / f).exists() for f in _PY_MANIFESTS)
    has_ts = (root / "package.json").exists()
    if not has_py and not has_ts:
        has_py = _has_nested_manifest(root, _PY_MANIFESTS)
        has_ts = _has_nested_manifest(root, ("package.json",))
    if has_py and has_ts:
        return Stack.MIXED
    if has_py:
        return Stack.PYTHON
    if has_ts:
        return Stack.TS_NEXT
    return Stack.GENERIC


def _template(name: str) -> str:
    return (files("aiorch") / "templates" / name).read_text(encoding="utf-8")


def _atomic_write(path: Path, text: str) -> None:
    atomic_write_text(path, text)


def ensure_gitignore(root: Path) -> None:
    entry = f"{CONTEXT_DIR}/{LOCAL_DIR}/"
    gi = root / ".gitignore"
    lines = gi.read_text(encoding="utf-8").splitlines() if gi.exists() else []
    if entry not in [line.strip() for line in lines]:
        with gi.open("a", encoding="utf-8") as fh:
            fh.write(("\n" if lines else "") + f"# ai-wrap runtime state (never commit)\n{entry}\n")


def tier0_markdown(stack: Stack, *, root: Path | None = None) -> str:
    if root is not None:
        from aiorch.state.tier0 import detect_checks

        detected = detect_checks(root, stack)
        if detected:
            return "\n".join(f"- **{name}:** `{' '.join(argv)}`" for name, argv in detected.items())
    if stack == Stack.MIXED:
        presets = TIER0_PRESETS[Stack.PYTHON] + TIER0_PRESETS[Stack.TS_NEXT]
    else:
        presets = TIER0_PRESETS[stack]
    return "\n".join(f"- **{label}:** `{cmd}`" for label, cmd in presets)


def initial_state(root: Path, name: str, stack: Stack) -> SessionState:
    state = SessionState(project=ProjectIdentity(name=name, stack=stack))
    if gitinfo.is_git_repo(root):
        state.branch = gitinfo.current_branch(root)
        state.head_sha = gitinfo.head_sha(root)
        state.recent_commits = gitinfo.recent_commits(root)
        state.working_tree_changes = gitinfo.changed_files(root)
    return state


def init_context(root: Path, name: str | None = None, stack: Stack | None = None) -> dict[str, list[str]]:
    """Scaffold .ai-context/. Returns {'created': [...], 'kept': [...]}."""
    created: list[str] = []
    kept: list[str] = []
    ctx = context_dir(root)
    for sub in (ctx, ctx / LOCAL_DIR / "cache", ctx / LOCAL_DIR / "logs"):
        sub.mkdir(parents=True, exist_ok=True)
    stack = stack or detect_stack(root)
    name = name or root.name
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    replacements = {
        "{{project_name}}": name,
        "{{stack}}": stack.value,
        "{{tier0}}": tier0_markdown(stack, root=root),
        "{{date}}": today,
    }

    def render(text: str) -> str:
        for key, value in replacements.items():
            text = text.replace(key, value)
        return text

    for filename in (ARCH_FILE, DECISIONS_FILE):
        target = ctx / filename
        if target.exists():
            kept.append(filename)
        else:
            _atomic_write(target, render(_template(filename)))
            created.append(filename)
    cfg = repo_config_path(root)
    if cfg.exists():
        kept.append("config.toml")
    else:
        body = (
            f'stack = "{stack.value}"\n'
            '# profile = "12gb"  # optional per-repo override of global default_profile\n\n'
            "[compression]\n"
            "budget_tokens = 1200        # max generated brief size\n"
            "num_ctx = 8192              # Ollama context window\n"
            "input_budget_tokens = 6000  # max filtered diff/log input tokens\n"
            "max_files = 40              # max changed files kept before truncation\n"
        )
        _atomic_write(cfg, body)
        created.append("config.toml")
    if state_path(root).exists():
        kept.extend([STATE_FILE, HANDOFF_FILE])
    else:
        save_state(root, initial_state(root, name, stack))
        created.extend([STATE_FILE, HANDOFF_FILE])
    ensure_gitignore(root)
    return {"created": created, "kept": kept}


def _read_state(root: Path) -> tuple[str, SessionState]:
    """Read SESSION_STATE.json once; returns the SHA-256 of the bytes read and the state parsed from those bytes."""
    path = state_path(root)
    if not path.exists():
        raise StateError(f"No {CONTEXT_DIR}/{STATE_FILE} in {root}. Run `ai-wrap init` first.")
    raw = path.read_bytes()
    try:
        return hashlib.sha256(raw).hexdigest(), SessionState.model_validate_json(raw)
    except ValidationError as exc:
        raise StateError(f"{path} failed schema validation:\n{exc}") from exc
    except ValueError as exc:
        raise StateError(f"{path} is not valid JSON: {exc}") from exc


def load_state(root: Path) -> SessionState:
    return _read_state(root)[1]


def state_fingerprint(root: Path) -> str:
    """SHA-256 of SESSION_STATE.json ("" when unreadable); compare two values to see whether another writer ran."""
    try:
        return hashlib.sha256(state_path(root).read_bytes()).hexdigest()
    except OSError:
        return ""


_HELD_STATE_LOCKS = threading.local()  # per thread: the state lock files this thread holds


@contextmanager
def state_lock(root: Path) -> Iterator[None]:
    """Hold `.ai-context/local/state.lock` for one read-modify-write.

    Nested use in one thread raises StateError at once instead of waiting on its own lock.
    """
    lock_path = context_dir(root) / LOCAL_DIR / "state.lock"
    key = os.path.normcase(str(lock_path.resolve()))
    held: set[str] | None = getattr(_HELD_STATE_LOCKS, "paths", None)
    if held is None:
        held = _HELD_STATE_LOCKS.paths = set()
    if key in held:
        raise StateError("nested .ai-context update (internal error)")
    held.add(key)
    try:
        with file_lock(lock_path):
            yield
    finally:
        held.discard(key)


_STATE_WRITE_TRIES = 5  # attempts of one update when SESSION_STATE.json keeps changing under it
_WRITE_MARKER = "state.write"
_MARKER_WAIT_S = 10.0  # how long to wait for another writer's marker
_MARKER_STALE_S = 30.0  # a marker older than this was left by a stopped process


def _marker_is_stale(marker: Path) -> bool:
    try:
        return time.time() - marker.stat().st_mtime > _MARKER_STALE_S
    except OSError:
        return False


@contextmanager
def _write_section(root: Path) -> Iterator[None]:
    """Hold an exclusive marker file (`.ai-context/local/state.write`) around the final check and the two writes.

    Windows and WSL processes on one checkout do not see each other's `file_lock`, but both honour `O_EXCL` on the
    same file, so this short section also excludes writers on the other OS. A marker older than `_MARKER_STALE_S` is
    removed as left by a stopped process; if two waiters remove it at once, the fingerprint check in `update_state`
    still catches a changed state file.
    """
    marker = context_dir(root) / LOCAL_DIR / _WRITE_MARKER
    marker.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    deadline = time.monotonic() + _MARKER_WAIT_S
    delay = 0.005
    while True:
        try:
            fd = os.open(marker, flags, 0o600)
            break
        except (FileExistsError, PermissionError):  # Windows reports a marker being deleted as PermissionError
            if _marker_is_stale(marker):
                try:
                    marker.unlink()
                except FileNotFoundError:
                    pass
                except PermissionError:
                    pass
                continue
            if time.monotonic() >= deadline:
                raise StateError(
                    f"Another program is saving {CONTEXT_DIR} ({CONTEXT_DIR}/{LOCAL_DIR}/{_WRITE_MARKER} exists). "
                    "If no ai-wrap command is running, delete that file and try again."
                ) from None
            time.sleep(delay)
            delay = min(0.05, delay * 2)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(f"{os.getpid()} {os.name} {time.time()}\n")
        yield
    finally:
        try:
            os.unlink(marker)
        except FileNotFoundError:
            pass


def _write_state(root: Path, state: SessionState) -> tuple[str, str]:
    """Write SESSION_STATE.json, then HANDOFF.md rendered from it (the caller holds `state_lock`)."""
    state_json = state.model_dump_json(indent=2) + "\n"
    handoff_md = render_handoff(state)
    _atomic_write(state_path(root), state_json)
    _atomic_write(handoff_path(root), handoff_md)
    return state_json, handoff_md


def shim_lock(root: Path):
    """Lock around rendering IDE shims, which read the state from disk (skips the refresh on timeout)."""
    return file_lock(context_dir(root) / LOCAL_DIR / "shims.lock", timeout_s=10)


def _after_write(
    root: Path, state: SessionState, state_json: str, handoff_md: str, *, record_checkpoint: bool, trigger: str
) -> None:
    """Refresh warm context and existing IDE shims, then record a checkpoint; each step is best effort."""
    try:
        from aiorch.state.warm_context import refresh_warm_context

        refresh_warm_context(root, force=True)
    except Exception:
        pass
    try:
        from aiorch.state.ide_sync import refresh_existing_shims

        with shim_lock(root):  # the last refresh to run renders the newest saved state
            refresh_existing_shims(root)
    except Exception:
        pass
    if record_checkpoint:
        try:
            from aiorch.telemetry.db import record_handoff_checkpoint

            record_handoff_checkpoint(
                root,
                head_sha=state.head_sha,
                branch=state.branch,
                objective=state.current_objective,
                next_action=state.next_action,
                state_json=state_json,
                handoff_md=handoff_md,
                trigger=trigger,
            )
        except Exception:
            pass


def save_state(root: Path, state: SessionState, *, record_checkpoint: bool = True, trigger: str = "update") -> Path:
    """Replace the whole state (init, history restore). Writers that change some fields use `update_state`."""
    with state_lock(root), _write_section(root):
        state_json, handoff_md = _write_state(root, state)
    _after_write(root, state, state_json, handoff_md, record_checkpoint=record_checkpoint, trigger=trigger)
    return handoff_path(root)


def _update_attempt(
    root: Path,
    mutate: Callable[[SessionState], object] | None,
    refresh_git: bool,
    append_commits: bool,
    before_write: Callable[[SessionState], None] | None,
) -> tuple[SessionState, int, str, str] | None:
    """One reload-modify-write; None when SESSION_STATE.json changed after it was read (nothing was written)."""
    base_fp, state = _read_state(root)
    appended = 0
    if refresh_git:
        state, appended = refresh_git_facts(state, root, append_commits=append_commits)
    if mutate is not None:
        mutate(state)  # after the git refresh, so a brief set here is not cleared by it
    state.touch()
    with _write_section(root):
        if state_fingerprint(root) != base_fp:
            return None
        if before_write is not None:
            before_write(state)
        state_json, handoff_md = _write_state(root, state)
    return state, appended, state_json, handoff_md


def update_state(
    root: Path,
    mutate: Callable[[SessionState], object] | None,
    *,
    refresh_git: bool = True,
    append_commits: bool = True,
    expected_fingerprint: str | None = None,
    record_checkpoint: bool = True,
    trigger: str = "update",
    before_write: Callable[[SessionState], None] | None = None,
) -> StateUpdate:
    """Change the saved state in one locked read-modify-write and re-render HANDOFF.md.

    Under `state_lock`: reload SESSION_STATE.json, refresh git facts (unless `refresh_git` is False), apply `mutate`
    to the fresh state, then write SESSION_STATE.json and HANDOFF.md. If `mutate` raises, nothing is written.
    A writer on the other OS (Windows and WSL on one checkout) does not see `state_lock`, so just before writing the
    file is checked again inside a short exclusive section; if it changed, the update starts over from the new
    content (at most `_STATE_WRITE_TRIES` times, then StateError). `mutate` can therefore run more than once and
    must change only the state it is given; `before_write(state)` is for side effects, runs once, after that check.
    Warm-context and shim refreshes and the checkpoint run after the lock is released. Run prompts and model calls
    before calling this, and pass the `state_fingerprint` taken when the caller read the state as
    `expected_fingerprint` to learn whether another session wrote in between.
    """
    with state_lock(root):
        changed = expected_fingerprint is not None and state_fingerprint(root) != expected_fingerprint
        for attempt in range(_STATE_WRITE_TRIES):
            if attempt:
                changed = True
                time.sleep(random.uniform(0.01, 0.05))
            done = _update_attempt(root, mutate, refresh_git, append_commits, before_write)
            if done is not None:
                break
        else:
            raise StateError(
                f"{STATE_FILE} kept changing while saving (another ai-wrap on this checkout?); "
                "nothing was written. Run the command again."
            )
    state, appended, state_json, handoff_md = done
    _after_write(root, state, state_json, handoff_md, record_checkpoint=record_checkpoint, trigger=trigger)
    return StateUpdate(state, appended, changed)


def _append_unique_commits(state: SessionState, commits: list) -> int:
    seen = {s.commit for s in state.completed_steps if s.commit}
    added = 0
    for commit in commits:
        if commit.sha and commit.sha in seen:
            continue
        state.completed_steps.append(CompletedStep(description=commit.subject, commit=commit.sha))
        if commit.sha:
            seen.add(commit.sha)
        added += 1
    return added


def refresh_git_facts(state: SessionState, root: Path, *, append_commits: bool = True) -> tuple[SessionState, int]:
    """Refresh auto-owned fields from git. Returns (new_state, new_commit_count)."""
    state = state.model_copy(deep=True)
    appended = 0
    if gitinfo.is_git_repo(root):
        tip = gitinfo.head_sha(root)  # read once: the commits listed and the recorded head end at the same commit
        new_commits = gitinfo.commits_since(root, state.head_sha, head=tip)
        if append_commits:
            appended = _append_unique_commits(state, new_commits)
        if new_commits:
            state.ai_brief = ""  # stale: HEAD advanced past the commit the brief described
        state.branch = gitinfo.current_branch(root)
        state.head_sha = tip
        state.recent_commits = gitinfo.recent_commits(root)
        state.working_tree_changes = gitinfo.changed_files(root)
    state.touch()
    return state, appended


def render_handoff(state: SessionState) -> str:
    def block(text: str, hint: str) -> str:
        return text if text.strip() else hint

    lines = [
        f"# Handoff — {state.project.name}",
        "",
        f"> Updated {state.updated_at:%Y-%m-%d %H:%M} UTC · Branch `{state.branch or 'n/a'}` "
        f"· HEAD `{(state.head_sha or 'no commits')[:7]}` · Provider: {state.active_provider}",
        "> Maintained by ai-wrap. `(auto)` sections refresh via `ai-wrap handoff update`; "
        "other sections are human-owned.",
        "",
        "## Project Identity & Stack",
        f"- **Project:** {state.project.name}",
        f"- **Stack:** {state.project.stack.value}",
        f"- **Machine mirror:** `{CONTEXT_DIR}/{STATE_FILE}` (schema v{state.version})",
        "",
        "## Architectural Guardrails",
    ]
    lines += [f"- {g}" for g in state.guardrails] or ["_None recorded._"]
    lines += [
        "",
        f"Full records: `{CONTEXT_DIR}/{ARCH_FILE}`, `{CONTEXT_DIR}/{DECISIONS_FILE}`.",
        "",
        "## Current Objective",
    ]
    lines += [
        block(state.current_objective, "_Not set — run `ai-wrap handoff update`._"),
        "",
        "## Completed Steps",
    ]
    lines += [f"- [x] {s.description}" + (f" (`{s.commit}`)" if s.commit else "") for s in state.completed_steps] or [
        "_None recorded._"
    ]
    lines += ["", "## Active Working Set"]
    lines += [f"- `{w.path}` — {w.purpose}" if w.purpose else f"- `{w.path}`" for w in state.active_working_set] or [
        "_None recorded._"
    ]
    lines += ["", "### Working tree changes (auto)"]
    lines += [f"- `{c.status.strip() or '??'}` `{c.path}`" for c in state.working_tree_changes] or [
        "_Clean working tree._"
    ]
    lines += ["", "## Known Issues & Open Decisions"]
    lines += [f"- {i}" for i in state.known_issues] or ["_None recorded._"]
    lines += ["", "## Immediate Next Action"]
    lines += [block(state.next_action, "_Not set — run `ai-wrap handoff update`._"), ""]
    if state.ai_brief:
        lines += ["## AI Diff Brief (auto)", state.ai_brief, ""]
    lines += [
        f"<sub>Generated by ai-wrap · state updated {state.updated_at.isoformat()} · "
        f"HEAD {state.head_sha or 'n/a'}</sub>",
        "",
    ]
    return "\n".join(lines)


def validate_context(root: Path) -> list[str]:
    issues: list[str] = []
    ctx = context_dir(root)
    if not ctx.is_dir():
        return [f"{CONTEXT_DIR}/ is missing. Run `ai-wrap init`."]
    for filename in (ARCH_FILE, DECISIONS_FILE, HANDOFF_FILE):
        if not (ctx / filename).exists():
            issues.append(f"Missing {CONTEXT_DIR}/{filename}")
    try:
        load_state(root)
    except StateError as exc:
        issues.append(str(exc))
    try:
        load_repo_config(root)
    except ConfigError as exc:
        issues.append(str(exc))
    hand = handoff_path(root)
    if hand.exists():
        text = hand.read_text(encoding="utf-8")
        for section in HANDOFF_SECTIONS:
            if f"## {section}" not in text:
                issues.append(f"{HANDOFF_FILE} is missing required section: {section}")
    return issues


HOOK_MARKER = "# ai-wrap-post-commit-reminder"
HOOK_BODY = (
    "#!/bin/sh\n"
    + HOOK_MARKER
    + "\n# Non-blocking staleness reminder; installed by `ai-wrap hook install`.\n"
    + "if command -v ai-wrap >/dev/null 2>&1; then\n"
    + '  ai-wrap status 2>/dev/null | grep -E "STALE:|Handoff is fresh" || true\n'
    + "elif command -v uv >/dev/null 2>&1; then\n"
    + '  uv run ai-wrap status 2>/dev/null | grep -E "STALE:|Handoff is fresh" || true\n'
    + "fi\n"
    + "exit 0\n"
)


def install_post_commit_hook(root: Path) -> tuple[bool, Path]:
    """Install the non-blocking post-commit staleness reminder. Returns (installed, path)."""
    if not gitinfo.is_git_repo(root):
        raise StateError(f"{root} is not a git repository; cannot install git hook.")
    target = gitinfo.git_path(root, "hooks/post-commit")
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() and HOOK_MARKER not in target.read_text(encoding="utf-8", errors="replace"):
        return False, target
    with target.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(HOOK_BODY)
    target.chmod(0o755)
    return True, target
