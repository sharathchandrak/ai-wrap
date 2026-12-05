"""Collect unified diffs from git for the compression pipeline."""

from __future__ import annotations

from pathlib import Path

from aiorch.state.gitinfo import git_text


def collect_diff(root: Path, *, staged: bool = False, ref: str | None = None) -> str:
    """Unified diff text.

    * default: ``git diff HEAD`` — staged + unstaged changes to tracked files
      (untracked files are intentionally out of scope for Phase 2).
    * ``staged=True``: ``git diff --cached``.
    * ``ref``: passed through verbatim, e.g. ``HEAD~1..HEAD`` or ``main...feature``.
    """
    if ref:
        return git_text(["diff", ref], root)
    if staged:
        return git_text(["diff", "--cached"], root)
    return git_text(["diff", "HEAD"], root)
