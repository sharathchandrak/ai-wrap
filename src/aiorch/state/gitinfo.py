"""Thin subprocess wrapper around git. No GitPython dependency.

All functions are read-only with respect to the repository.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from aiorch.config import CONTEXT_DIR
from aiorch.state.schema import Commit, FileChange

_FIELD_SEP = "\x1f"
# Auto-rendered state files: listing them as working-tree changes is self-referential (D9).
_AUTO_STATE_PATHS = frozenset({f"{CONTEXT_DIR}/HANDOFF.md", f"{CONTEXT_DIR}/SESSION_STATE.json"})


class GitError(RuntimeError):
    pass


def _git(args: list[str], cwd: Path, *, timeout: float = 15.0) -> str:
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        raise GitError(f"git {' '.join(args)} failed: {exc}") from exc
    if proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout


def git_path(cwd: Path, rel: str) -> Path:
    """Resolve a git-internal path (works inside linked worktrees and submodules)."""
    raw = _git(["rev-parse", "--git-path", rel], cwd).strip()
    p = Path(raw)
    return p if p.is_absolute() else (cwd / p).resolve()


def git_text(args: list[str], cwd: Path) -> str:
    """Public read-only git invocation used by other modules (e.g. diff collection)."""
    return _git(args, cwd)


def tracked_files(cwd: Path) -> list[str]:
    """Return NUL-delimited tracked file paths from git ls-files."""
    try:
        out = _git(["ls-files", "-z"], cwd)
    except GitError:
        return []
    return [entry for entry in out.split("\0") if entry]


def is_git_repo(path: Path) -> bool:
    try:
        return _git(["rev-parse", "--is-inside-work-tree"], path).strip() == "true"
    except GitError:
        return False


def current_branch(cwd: Path) -> str:
    try:
        return _git(["rev-parse", "--abbrev-ref", "HEAD"], cwd).strip()
    except GitError:
        # Repository with zero commits: HEAD does not resolve yet.
        try:
            return _git(["symbolic-ref", "--short", "HEAD"], cwd).strip()
        except GitError:
            return ""


def head_sha(cwd: Path) -> str | None:
    try:
        return _git(["rev-parse", "HEAD"], cwd).strip()
    except GitError:
        return None


def _parse_log(output: str) -> list[Commit]:
    commits = []
    for line in output.splitlines():
        parts = line.split(_FIELD_SEP)
        if len(parts) == 3:
            commits.append(Commit(sha=parts[0], subject=parts[1], date=parts[2]))
    return commits


def recent_commits(cwd: Path, n: int = 5, *, exclude_context: bool = False) -> list[Commit]:
    if head_sha(cwd) is None:
        return []
    fmt = _FIELD_SEP.join(["%h", "%s", "%cs"])
    args = ["log", "-n", str(n), f"--pretty=format:{fmt}"]
    if exclude_context:
        args += ["--", ".", f":(exclude){CONTEXT_DIR}/"]
    return _parse_log(_git(args, cwd))


def commits_since(cwd: Path, sha: str | None, fallback_n: int = 5, *, head: str | None = None) -> list[Commit]:
    """Commits in ``sha..head`` (oldest first; ``head`` defaults to HEAD), excluding state-only changes.

    ``.ai-context/`` is excluded so that committing the handoff artifacts
    themselves never makes the handoff stale (fixed-point protocol).
    Without a recorded ``sha`` (the context was created before the first commit) the newest 20 commits are listed.
    """
    tip = head or head_sha(cwd)
    if tip is None:
        return []
    fmt = _FIELD_SEP.join(["%h", "%s", "%cs"])
    pathspec = [".", f":(exclude){CONTEXT_DIR}/"]
    try:
        window = ["-n", "20", tip] if sha is None else [f"{sha}..{tip}"]
        out = _git(["log", "--reverse", *window, f"--pretty=format:{fmt}", "--", *pathspec], cwd)
    except GitError:
        # Recorded sha is unknown to this clone (rebase, filter, ...).
        return recent_commits(cwd, fallback_n, exclude_context=True)
    return _parse_log(out)


def recent_touched_files(cwd: Path, n: int = 5) -> list[str]:
    """Deduplicated repo-relative POSIX paths touched in the last ``n`` commits (excluding ``.ai-context/``)."""
    if not head_sha(cwd):
        return []
    try:
        out = _git(
            ["log", "-n", str(max(1, n)), "--name-only", "--pretty=format:", "--", ".", f":(exclude){CONTEXT_DIR}/"],
            cwd,
        )
    except GitError:
        return []
    seen: set[str] = set()
    touched: list[str] = []
    for raw in out.splitlines():
        path = raw.strip().replace("\\", "/")
        if path and path not in seen:
            seen.add(path)
            touched.append(path)
    return touched


def changed_files_between(cwd: Path, from_sha: str, to_sha: str = "HEAD") -> set[str] | None:
    """Return normalized paths changed between two git refs, or ``None`` when unavailable."""
    if not from_sha or not to_sha:
        return None
    try:
        out = _git(["diff", "--name-only", from_sha, to_sha], cwd)
    except GitError:
        return None
    return {line.strip().replace("\\", "/") for line in out.splitlines() if line.strip()}


def changed_files(cwd: Path, *, exclude_auto_state: bool = True) -> list[FileChange]:
    """Staged, unstaged and untracked changes from porcelain v1 (-z parsing).

    ``HANDOFF.md`` / ``SESSION_STATE.json`` are excluded by default because ai-wrap itself renders them.
    """
    out = _git(["status", "--porcelain=v1", "-z"], cwd)
    changes: list[FileChange] = []
    entries = out.split("\0")
    i = 0
    while i < len(entries):
        entry = entries[i]
        if len(entry) < 4:
            i += 1
            continue
        status, path = entry[:2], entry[3:]
        if not (exclude_auto_state and path.replace("\\", "/") in _AUTO_STATE_PATHS):
            changes.append(FileChange(status=status, path=path))
        if "R" in status or "C" in status:
            i += 1  # skip the rename/copy source path entry
        i += 1
    return changes
