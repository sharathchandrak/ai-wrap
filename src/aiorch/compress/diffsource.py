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


def collect_stat(root: Path, *, staged: bool = False, ref: str | None = None, max_lines: int = 200) -> str:
    """``git diff --stat`` for the same selection: complete, deterministic file list.

    Prepended to the compressor prompt so even a 3B model knows every changed
    file (with line counts) when the patches themselves are filtered/truncated.
    """
    args = ["diff", "--stat"]
    if ref:
        args.append(ref)
    elif staged:
        args.append("--cached")
    else:
        args.append("HEAD")
    stat = git_text(args, root).strip()
    lines = stat.splitlines()
    if len(lines) > max_lines:
        lines = lines[:max_lines] + [f"... ({len(lines) - max_lines} stat lines omitted by ai-wrap)"]
    return "\n".join(lines)
