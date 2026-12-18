"""Deterministic archival helpers for long-lived `.ai-context/` artifacts (D5-safe)."""

from __future__ import annotations

import re
from pathlib import Path

from aiorch.compress.filtering import estimate_tokens
from aiorch.config import atomic_write_text, file_lock
from aiorch.state.schema import CompletedStep, SessionState
from aiorch.state.store import (
    DECISIONS_FILE,
    LOCAL_DIR,
    StateError,
    context_dir,
    load_state,
    render_handoff,
    update_state,
)

ARCHIVE_DIR = "archive"
DECISIONS_ARCHIVE_FILE = "DECISIONS-archive.md"
COMPLETED_STEPS_ARCHIVE_FILE = "COMPLETED_STEPS.md"
ARCHIVED_INDEX_HEADING = "## Archived Decisions"
ARCHIVED_INDEX_MARKER = "<!-- ai-wrap:archived-decisions -->"
DEFAULT_KEEP_DECISIONS = 8
DEFAULT_KEEP_STEPS = 15

_DECISION_HEADING_RE = re.compile(r"^## D-(\d{4})\b(.*)$", re.MULTILINE)
_STEP_ARCHIVE_FILE_RE = re.compile(r"^- \[x\] .+$")


def _clean_decision_title(raw_suffix: str) -> str:
    return raw_suffix.lstrip(" \t\u2014-:").strip()


def _split_level2_sections(text: str) -> tuple[str, list[str]]:
    """Split markdown into (preamble, level-2 `## ` sections), ignoring fenced code blocks."""
    preamble_lines: list[str] = []
    sections: list[list[str]] = []
    in_fence = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
        if not in_fence and line.startswith("## "):
            sections.append([line])
        elif sections:
            sections[-1].append(line)
        else:
            preamble_lines.append(line)
    preamble = "\n".join(preamble_lines).rstrip()
    blocks = ["\n".join(sec).strip() for sec in sections if any(s.strip() for s in sec)]
    return preamble, blocks


def _is_managed_index_section(block: str) -> bool:
    first_line = block.splitlines()[0] if block else ""
    if not first_line.startswith(ARCHIVED_INDEX_HEADING):
        return False
    return ARCHIVED_INDEX_MARKER in block or DECISIONS_ARCHIVE_FILE in block


def _parse_decision_block(block: str) -> tuple[int, str, str] | None:
    first_line = block.splitlines()[0] if block else ""
    match = _DECISION_HEADING_RE.match(first_line)
    if match is None:
        return None
    return int(match.group(1)), _clean_decision_title(match.group(2)), block.strip()


def _parse_decision_sections(text: str) -> tuple[str, list[str], list[tuple[int, str, str]]]:
    preamble, blocks = _split_level2_sections(text)
    custom_sections: list[str] = []
    entries: list[tuple[int, str, str]] = []
    for block in blocks:
        if _is_managed_index_section(block):
            continue
        parsed = _parse_decision_block(block)
        if parsed is not None:
            entries.append(parsed)
        else:
            custom_sections.append(block)
    return preamble, custom_sections, entries


def _merge_decision_entries(
    existing: list[tuple[int, str, str]],
    incoming: list[tuple[int, str, str]],
) -> list[tuple[int, str, str]]:
    merged: dict[int, tuple[int, str, str]] = {item[0]: item for item in existing}
    for item in incoming:
        merged.setdefault(item[0], item)
    return [merged[k] for k in sorted(merged)]


def _render_decisions_archive(project_name: str, entries: list[tuple[int, str, str]]) -> str:
    header = (
        f"# Archived Decisions — {project_name}\n\n"
        "> Historical architectural decisions archived from `.ai-context/DECISIONS.md`.\n"
        "> Decision IDs remain globally unique (`next_decision_id` scans both files)."
    )
    parts = [header] + [block for _, _, block in entries]
    return "\n\n".join(parts).rstrip() + "\n"


def _render_archived_index(entries: list[tuple[int, str, str]]) -> str:
    if not entries:
        return ""
    lines = [
        ARCHIVED_INDEX_HEADING,
        "",
        ARCHIVED_INDEX_MARKER,
        f"Full history: `.ai-context/{ARCHIVE_DIR}/{DECISIONS_ARCHIVE_FILE}`.",
        "",
    ]
    for decision_id, title, _ in entries:
        suffix = f" — {title}" if title else ""
        lines.append(f"- **D-{decision_id:04d}**{suffix}")
    return "\n".join(lines)


def _render_active_decisions(
    preamble: str,
    custom_sections: list[str],
    archived_entries: list[tuple[int, str, str]],
    kept_entries: list[tuple[int, str, str]],
) -> str:
    parts: list[str] = []
    if preamble:
        parts.append(preamble)
    parts.extend(sec for sec in custom_sections if sec)
    index_block = _render_archived_index(archived_entries)
    if index_block:
        parts.append(index_block)
    parts.extend(block for _, _, block in kept_entries)
    return ("\n\n".join(parts).rstrip() + "\n") if parts else "\n"


def next_decision_id(ctx: Path) -> int:
    """Return next unused D-NNNN ID across DECISIONS.md and DECISIONS-archive.md."""
    ids: list[int] = []
    for path in (ctx / DECISIONS_FILE, ctx / ARCHIVE_DIR / DECISIONS_ARCHIVE_FILE):
        if path.is_file():
            text = path.read_text(encoding="utf-8", errors="replace")
            ids.extend(int(m.group(1)) for m in _DECISION_HEADING_RE.finditer(text))
    return max(ids, default=0) + 1


def archive_decisions(
    root: Path,
    *,
    keep: int = DEFAULT_KEEP_DECISIONS,
    dry_run: bool = False,
) -> dict:
    """Archive oldest D-NNNN entries from `.ai-context/DECISIONS.md` to `.ai-context/archive/`."""
    if keep < 0:
        raise ValueError("keep must be >= 0")
    ctx = context_dir(root)
    decisions_path = ctx / DECISIONS_FILE
    if not ctx.is_dir() or not decisions_path.is_file():
        raise StateError(f"No .ai-context/{DECISIONS_FILE} found in {root}. Run `ai-wrap init` first.")

    original_text = decisions_path.read_text(encoding="utf-8", errors="replace")
    before_tokens = estimate_tokens(original_text)
    preamble, custom_sections, active_entries = _parse_decision_sections(original_text)
    archive_file = ctx / ARCHIVE_DIR / DECISIONS_ARCHIVE_FILE

    if len(active_entries) <= keep:
        return {
            "archived_count": 0,
            "kept_count": len(active_entries),
            "archived_ids": [],
            "before_tokens": before_tokens,
            "after_tokens": before_tokens,
            "tokens_saved": 0,
            "archive_path": str(archive_file),
            "dry_run": dry_run,
        }

    split_at = len(active_entries) if keep == 0 else len(active_entries) - keep
    to_archive = active_entries[:split_at]
    to_keep = active_entries[split_at:]

    existing_archived: list[tuple[int, str, str]] = []
    if archive_file.is_file():
        _, _, existing_archived = _parse_decision_sections(archive_file.read_text(encoding="utf-8", errors="replace"))
    merged_archive = _merge_decision_entries(existing_archived, to_archive)

    archive_text = _render_decisions_archive(root.resolve().name, merged_archive)
    updated_text = _render_active_decisions(preamble, custom_sections, merged_archive, to_keep)
    after_tokens = estimate_tokens(updated_text)

    if not dry_run:
        with file_lock(ctx / LOCAL_DIR / "state.lock"):
            archive_file.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(archive_file, archive_text)
            atomic_write_text(decisions_path, updated_text)

    return {
        "archived_count": len(to_archive),
        "kept_count": len(to_keep),
        "archived_ids": [f"D-{entry[0]:04d}" for entry in to_archive],
        "before_tokens": before_tokens,
        "after_tokens": after_tokens,
        "tokens_saved": max(0, before_tokens - after_tokens),
        "archive_path": str(archive_file),
        "dry_run": dry_run,
    }


def _format_step_line(step: CompletedStep) -> str:
    return f"- [x] {step.description}" + (f" (`{step.commit}`)" if step.commit else "")


def _merge_step_lines(archive_file: Path, new_lines: list[str]) -> list[str]:
    existing: list[str] = []
    if archive_file.is_file():
        for line in archive_file.read_text(encoding="utf-8", errors="replace").splitlines():
            if _STEP_ARCHIVE_FILE_RE.match(line.strip()):
                existing.append(line.strip())
    seen: set[str] = set()
    merged: list[str] = []
    for line in (*existing, *new_lines):
        if line not in seen:
            seen.add(line)
            merged.append(line)
    return merged


def archive_completed_steps(
    root: Path,
    *,
    keep: int = DEFAULT_KEEP_STEPS,
    dry_run: bool = False,
) -> dict:
    """Archive oldest completed steps from `SESSION_STATE.json` to `.ai-context/archive/`."""
    if keep < 0:
        raise ValueError("keep must be >= 0")
    ctx = context_dir(root)
    state = load_state(root)
    before_handoff_tokens = estimate_tokens(render_handoff(state))
    before_state_tokens = estimate_tokens(state.model_dump_json(indent=2) + "\n")
    archive_file = ctx / ARCHIVE_DIR / COMPLETED_STEPS_ARCHIVE_FILE

    if len(state.completed_steps) <= keep:
        return {
            "archived_count": 0,
            "kept_count": len(state.completed_steps),
            "before_handoff_tokens": before_handoff_tokens,
            "after_handoff_tokens": before_handoff_tokens,
            "before_state_tokens": before_state_tokens,
            "after_state_tokens": before_state_tokens,
            "tokens_saved": 0,
            "archive_path": str(archive_file),
            "dry_run": dry_run,
        }
    if dry_run:
        return _plan_steps_archive(state, archive_file, keep, dry_run=True)[2]

    report: dict = {}
    planned: dict[str, str] = {}

    def archive_oldest(current: SessionState) -> None:
        # Split the state as saved now (under the state lock), not the copy read above. This can run again when the
        # state file changed before it was written, so it only plans; the archive file is written by `write_archive`.
        archive_text, to_keep, plan = _plan_steps_archive(current, archive_file, keep, dry_run=False)
        planned["text"] = archive_text if plan["archived_count"] else ""
        current.completed_steps = to_keep
        report.clear()
        report.update(plan)

    def write_archive(_state: SessionState) -> None:
        # Archive first, then the state: a crash in between leaves a duplicate archive line, never a lost step.
        if planned["text"]:
            archive_file.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(archive_file, planned["text"])

    update_state(root, archive_oldest, refresh_git=False, trigger="archive", before_write=write_archive)
    return report


def _plan_steps_archive(
    state: SessionState, archive_file: Path, keep: int, *, dry_run: bool
) -> tuple[str, list[CompletedStep], dict]:
    """Archive file text, the steps to keep, and the report for archiving all but the newest `keep` steps."""
    before_handoff_tokens = estimate_tokens(render_handoff(state))
    before_state_tokens = estimate_tokens(state.model_dump_json(indent=2) + "\n")
    split_at = len(state.completed_steps) if keep == 0 else max(0, len(state.completed_steps) - keep)
    to_archive = state.completed_steps[:split_at]
    to_keep = state.completed_steps[split_at:]

    merged_lines = _merge_step_lines(archive_file, [_format_step_line(step) for step in to_archive])
    header = (
        f"# Archived Completed Steps — {state.project.name}\n\n"
        "> Historical completed steps archived from `.ai-context/SESSION_STATE.json` and `HANDOFF.md`."
    )
    archive_text = header + "\n\n" + "\n".join(merged_lines) + "\n"

    new_state = state.model_copy(deep=True)
    new_state.completed_steps = to_keep
    new_state.touch()
    after_handoff_tokens = estimate_tokens(render_handoff(new_state))
    after_state_tokens = estimate_tokens(new_state.model_dump_json(indent=2) + "\n")
    before_total = before_handoff_tokens + before_state_tokens
    after_total = after_handoff_tokens + after_state_tokens

    report = {
        "archived_count": len(to_archive),
        "kept_count": len(to_keep),
        "before_handoff_tokens": before_handoff_tokens,
        "after_handoff_tokens": after_handoff_tokens,
        "before_state_tokens": before_state_tokens,
        "after_state_tokens": after_state_tokens,
        "tokens_saved": max(0, before_total - after_total),
        "archive_path": str(archive_file),
        "dry_run": dry_run,
    }
    return archive_text, to_keep, report


def archive_context(
    root: Path,
    *,
    keep_decisions: int = DEFAULT_KEEP_DECISIONS,
    keep_steps: int = DEFAULT_KEEP_STEPS,
    include_decisions: bool = True,
    include_steps: bool = True,
    dry_run: bool = False,
) -> dict:
    """Archive old DECISIONS.md entries and/or completed_steps deterministically."""
    decisions_res = archive_decisions(root, keep=keep_decisions, dry_run=dry_run) if include_decisions else None
    steps_res = archive_completed_steps(root, keep=keep_steps, dry_run=dry_run) if include_steps else None
    total_saved = (decisions_res["tokens_saved"] if decisions_res else 0) + (
        steps_res["tokens_saved"] if steps_res else 0
    )
    return {
        "dry_run": dry_run,
        "decisions": decisions_res,
        "completed_steps": steps_res,
        "total_tokens_saved": total_saved,
    }
