"""Opt-in gitignored IDE rule shims projecting .ai-context/ into Claude/Cursor/Cline/Copilot/AGENTS.md.

D5-safe: zero proxy/router imports. Guards unmanaged files via <!-- ai-wrap:managed -->
and excludes generated shims in .git/info/exclude rather than modifying tracked .gitignore.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from aiorch.config import atomic_write_text
from aiorch.state import gitinfo
from aiorch.state.brief import build_handoff_prompt

MANAGED_MARKER = "<!-- ai-wrap:managed -->"

SHIM_TARGETS: dict[str, str] = {
    "claude": ".claude/CLAUDE.local.md",
    "cursor": ".cursor/rules/ai-wrap.mdc",
    "cline": ".clinerules/ai-wrap.md",
    "copilot": ".github/copilot-instructions.md",
    "agents": "AGENTS.md",
}
DEFAULT_TARGETS = ("claude", "cursor", "cline")


class IdeSyncError(RuntimeError):
    """Raised when an IDE shim target is invalid or would clobber an unmanaged file."""


def _validate_targets(targets: Sequence[str] | None, *, default_all: bool = False) -> list[str]:
    selected = list(targets) if targets is not None else list(SHIM_TARGETS if default_all else DEFAULT_TARGETS)
    normalized: list[str] = []
    for raw in selected:
        key = raw.strip().lower()
        if key not in SHIM_TARGETS:
            known = ", ".join(SHIM_TARGETS)
            raise IdeSyncError(f"Unknown IDE shim target '{raw}'. Choose from: {known}")
        if key not in normalized:
            normalized.append(key)
    return normalized


def _maybe_refresh_warm_for_cline(root: Path) -> None:
    try:
        from aiorch.state.warm_context import refresh_warm_context

        refresh_warm_context(root)
    except Exception:
        pass


def _render_shim(root: Path, target: str) -> str:
    if target == "cline":
        _maybe_refresh_warm_for_cline(root)
    brief = build_handoff_prompt(root, include_warm=(target == "cline"))
    body = "\n".join(
        [
            MANAGED_MARKER,
            "# ai-wrap Project Context (auto-generated shim — do not commit)",
            "",
            "- Read `.ai-context/ARCHITECTURE.md` and `.ai-context/DECISIONS.md` before changing contracts.",
            "- Run lint/tests via `ai-wrap check <name>` / `ai-wrap run -- <cmd>` (or MCP `run_tier0`) and distill "
            "diffs/logs with `ai-wrap compress diff|log`.",
            "- Refresh state at checkpoints with `ai-wrap handoff update` (or MCP `update_handoff`).",
            "",
            brief,
            "",
        ]
    )
    if target == "cursor":
        frontmatter = "\n".join(
            [
                "---",
                "description: ai-wrap repository handoff and architecture rules",
                "alwaysApply: true",
                "---",
                "",
            ]
        )
        return frontmatter + body
    return body


def _ensure_git_excludes(root: Path, rel_paths: list[str]) -> bool:
    if not rel_paths or not gitinfo.is_git_repo(root):
        return False
    exclude_path = gitinfo.git_path(root, "info/exclude")
    existing = exclude_path.read_text(encoding="utf-8") if exclude_path.exists() else ""
    existing_lines = {ln.strip() for ln in existing.splitlines() if ln.strip() and not ln.strip().startswith("#")}
    missing = [p for p in rel_paths if p not in existing_lines]
    if not missing:
        return False
    header = "# ai-wrap managed IDE shims"
    block_lines = ([] if header in existing.splitlines() else [header]) + missing
    sep = "\n" if existing and not existing.endswith("\n") else ""
    new_text = existing + sep + "\n".join(block_lines) + "\n"
    atomic_write_text(exclude_path, new_text)
    return True


def _check_cline_legacy_file(resolved: Path) -> None:
    if (resolved / ".clinerules").is_file():
        raise IdeSyncError(
            "Legacy single-file '.clinerules' exists; migrate it to a '.clinerules/' directory or exclude 'cline'."
        )


def sync_ide_shims(
    root: Path,
    *,
    targets: Sequence[str] | None = None,
    git_exclude: bool = True,
    force: bool = False,
) -> dict:
    """Write managed IDE rule shims and optionally register them in .git/info/exclude."""
    resolved = root.resolve()
    chosen = _validate_targets(targets, default_all=False)
    for key in chosen:
        if key == "cline":
            _check_cline_legacy_file(resolved)
        rel = SHIM_TARGETS[key]
        dest = resolved / rel
        if dest.exists() and not force:
            existing = dest.read_text(encoding="utf-8", errors="replace")
            if MANAGED_MARKER not in existing:
                raise IdeSyncError(f"Refusing to overwrite unmanaged file '{rel}'; pass --force to replace.")

    excluded = _ensure_git_excludes(resolved, [SHIM_TARGETS[k] for k in chosen]) if git_exclude else False
    written: list[str] = []
    for key in chosen:
        rel = SHIM_TARGETS[key]
        atomic_write_text(resolved / rel, _render_shim(resolved, key))
        written.append(rel)

    return {"written": written, "excluded": excluded}


def refresh_existing_shims(root: Path) -> list[str]:
    """Re-render only IDE shim files already on disk bearing the ai-wrap managed marker."""
    resolved = root.resolve()
    refreshed: list[str] = []
    for key, rel in SHIM_TARGETS.items():
        if key == "cline" and (resolved / ".clinerules").is_file():
            continue
        dest = resolved / rel
        if not dest.is_file():
            continue
        existing = dest.read_text(encoding="utf-8", errors="replace")
        if MANAGED_MARKER not in existing:
            continue
        atomic_write_text(dest, _render_shim(resolved, key))
        refreshed.append(rel)
    return refreshed


def _eligible_default_keys(resolved: Path) -> list[str]:
    ordered = [*DEFAULT_TARGETS, *(k for k in SHIM_TARGETS if k not in DEFAULT_TARGETS)]
    eligible: list[str] = []
    for key in ordered:
        if key == "cline" and (resolved / ".clinerules").is_file():
            continue
        dest = resolved / SHIM_TARGETS[key]
        if dest.is_file():
            if MANAGED_MARKER not in dest.read_text(encoding="utf-8", errors="replace"):
                continue
        elif key not in DEFAULT_TARGETS or dest.exists():
            continue
        eligible.append(key)
    return eligible


def ensure_default_shims(root: Path, *, git_exclude: bool = True) -> list[str]:
    """Create missing default shims and refresh managed ones (explicit resume/sync only).

    Unmanaged user files and a legacy single-file ``.clinerules`` are skipped, never overwritten.
    """
    resolved = root.resolve()
    eligible = _eligible_default_keys(resolved)
    if git_exclude and eligible:
        _ensure_git_excludes(resolved, [SHIM_TARGETS[k] for k in eligible])
    synced: list[str] = []
    for key in eligible:
        rel = SHIM_TARGETS[key]
        atomic_write_text(resolved / rel, _render_shim(resolved, key))
        synced.append(rel)
    return synced


def clean_ide_shims(root: Path, *, targets: Sequence[str] | None = None) -> dict:
    """Delete ai-wrap-managed IDE shims while leaving any user-authored files intact."""
    resolved = root.resolve()
    chosen = _validate_targets(targets, default_all=True)
    removed: list[str] = []
    skipped: list[str] = []
    for key in chosen:
        rel = SHIM_TARGETS[key]
        dest = resolved / rel
        if not dest.exists():
            continue
        content = dest.read_text(encoding="utf-8", errors="replace")
        if MANAGED_MARKER in content:
            dest.unlink()
            removed.append(rel)
        else:
            skipped.append(rel)
    return {"removed": removed, "skipped": skipped}
