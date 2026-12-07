"""Collect unified diffs from git for the compression pipeline."""

from __future__ import annotations

from pathlib import Path

from aiorch.state.gitinfo import GitError, git_text, head_sha

_EMPTY_TREE_SHA = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


def _validate_ref(ref: str) -> str:
    if not ref or ref.startswith("-") or any(ch.isspace() for ch in ref) or "\x00" in ref:
        raise GitError(f"Invalid git ref '{ref}': must not start with '-' or contain whitespace.")
    return ref


def _diff_target_args(root: Path, *, staged: bool, ref: str | None) -> list[str]:
    if ref:
        return [_validate_ref(ref), "--"]
    if staged:
        return ["--cached", "--"]
    if head_sha(root) is None:
        return [_EMPTY_TREE_SHA, "--"]
    return ["HEAD", "--"]


def collect_diff(root: Path, *, staged: bool = False, ref: str | None = None) -> str:
    """Unified diff text (with core.quotePath=false for non-ASCII paths)."""
    args = ["-c", "core.quotePath=false", "diff", *_diff_target_args(root, staged=staged, ref=ref)]
    try:
        return git_text(args, root)
    except GitError:
        if ref is None and not staged and head_sha(root) is None:
            return git_text(["-c", "core.quotePath=false", "diff", "--cached", "--"], root)
        raise


def collect_stat(root: Path, *, staged: bool = False, ref: str | None = None, max_lines: int = 200) -> str:
    """``git diff --stat`` for the same selection: complete, deterministic file list."""
    args = ["-c", "core.quotePath=false", "diff", "--stat", *_diff_target_args(root, staged=staged, ref=ref)]
    try:
        stat = git_text(args, root).strip()
    except GitError:
        if ref is None and not staged and head_sha(root) is None:
            stat = git_text(["-c", "core.quotePath=false", "diff", "--stat", "--cached", "--"], root).strip()
        else:
            raise
    lines = stat.splitlines()
    if len(lines) > max_lines:
        lines = lines[:max_lines] + [f"... ({len(lines) - max_lines} stat lines omitted by ai-wrap)"]
    return "\n".join(lines)
