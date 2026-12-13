"""Deterministic, zero-LLM skeletons for diffs and logs (pure functions, ASCII punctuation only).

* Diff skeleton: complete post-exclusion file summary (+add/-del) plus risk-ranked ``@@`` hunk headers.
* Log skeleton: deduplicated error/traceback clusters labeled with line ranges that stay valid for the
  capture file, even when an oversized log was trimmed (``[capture lines C1-C2]`` for retained head/tail
  clusters, ``[orig lines L1-L2; omitted from 500KB capture]`` for clusters inside the omitted middle).
"""

from __future__ import annotations

import re

from aiorch.compress.captures import CaptureSlice
from aiorch.compress.filtering import DiffFile, estimate_tokens, normalize_newlines, truncate_log

FAILURE_ANCHOR_RES: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p)
    for p in (
        r"Traceback \(most recent call last\):",
        r"^\s*(?:FAILED|FAIL)\s+\S",
        r"--- FAIL:",
        r"^\s*test\s+\S+\s+\.\.\.\s+FAILED\b",
        r"^\s*panic:",
        r"\bpanicked at\b",
        r"^\s*npm ERR!",
        r"\bERR_[A-Z0-9_]+\b",
        r"(?:^|[\s:(])[A-Z][A-Za-z0-9_]*(?:Error|Exception)(?::|\s|$)",
        r"^E\s+\S",
        r"\berror\[E\d+\]",
        r"\berror TS\d+",
        r":\d+:\d+:\s+[A-Z]+\d+\b",  # ruff / flake8
        r":\d+:(?:\d+:)?\s+error:",  # mypy / eslint / tsc
        r"^\s*(?:error|fatal):\s+\S",
        r"^::error(?:\s+[^:]*)?::",
        r"(?:^|\s)(?:ERROR|FATAL)(?:\s|:|\[|$)",
        r"^\s*Found [1-9]\d* errors?\b",
        r"\bexit(?:ed)?(?:\s+with)?\s+code\s+[1-9]\d*\b",
        r"Command not found",
        r"timed out",
    )
)

_Cluster = tuple[int, int, int, tuple[tuple[int, int], ...]]  # (lo, hi, repeat_count, extra_spans), 0-based
_HEADER_CAP = 160
_EXTRA_SPAN_CAP = 10
_VOLATILE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b"), "<TS>"),
    (re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"), "<UUID>"),
    (re.compile(r"\b0x[0-9a-fA-F]{4,}\b"), "<HEX>"),
    (re.compile(r"\b\d+(?:\.\d+)?\s*(?:ms|s)\b"), "<DUR>"),
)


def is_failure_line(line: str) -> bool:
    return any(rx.search(line) for rx in FAILURE_ANCHOR_RES)


# --------------------------------------------------------------------------- diff skeleton


def _patch_stats(patch: str) -> tuple[int, int, list[str]]:
    """(added, deleted, hunk headers). Lines before the first ``@@`` are file headers, never counted."""
    added = deleted = 0
    hunks: list[str] = []
    in_hunk = False
    for line in patch.splitlines():
        if line.startswith("@@"):
            in_hunk = True
            hunks.append(line[:_HEADER_CAP])
        elif in_hunk and line.startswith("+"):
            added += 1
        elif in_hunk and line.startswith("-"):
            deleted += 1
    return added, deleted, hunks


def _hunk_section(stats: list[tuple[str, int, int, list[str]]], remaining_tokens: int) -> tuple[list[str], int, int]:
    """Hunk-header lines that fit ``remaining_tokens`` plus counts of omitted (hunks, files)."""
    out: list[str] = []
    used = 0
    omitted_hunks = 0
    omitted_files = 0
    for path, _added, _deleted, hunks in stats:
        shown = 0
        for hunk in hunks:
            cost = estimate_tokens(hunk) + 1 + (estimate_tokens(path) + 1 if shown == 0 else 0)
            if used + cost > remaining_tokens:
                omitted_hunks += 1
                continue
            if shown == 0:
                out.append(path)
            out.append(f"  {hunk}")
            used += cost
            shown += 1
        if hunks and shown == 0:
            omitted_files += 1
    return out, omitted_hunks, omitted_files


def diff_file_summary(kept_files: list[DiffFile], patched_paths: list[str] | set[str]) -> str:
    """Secret-safe, post-exclusion file list for LLM prompts; flags files whose patch was dropped for budget."""
    patched = set(patched_paths)
    rows = []
    for f in kept_files:
        added, deleted, _ = _patch_stats(f.patch)
        suffix = "" if f.path in patched else " (stat only; patch omitted for budget)"
        rows.append(f"- {f.path} (+{added}/-{deleted}){suffix}")
    return "\n".join(rows)


def build_diff_skeleton(
    kept_files: list[DiffFile], *, notes: list[str], capture_path: str | None, budget_tokens: int
) -> str:
    stats = [(f.path, *_patch_stats(f.patch)) for f in kept_files]
    total_add = sum(s[1] for s in stats)
    total_del = sum(s[2] for s in stats)
    lines = [f"Changed files ({len(stats)}): +{total_add}/-{total_del}"]
    lines += [f"- {path} (+{added}/-{deleted})" for path, added, deleted, _ in stats]
    remaining = budget_tokens - estimate_tokens("\n".join(lines))
    hunk_lines, omitted_hunks, omitted_files = _hunk_section(stats, max(0, remaining))
    if hunk_lines:
        lines += ["", "Hunks:", *hunk_lines]
    if omitted_hunks:
        lines.append(f"... (+{omitted_files} files / +{omitted_hunks} hunks omitted)")
    if notes:
        lines += ["", "Notes:", *[f"- {n}" for n in notes]]
    if capture_path:
        lines += ["", f"Raw scrubbed diff: {capture_path}"]
    return "\n".join(lines)


def build_compact_diff_brief(kept_files: list[DiffFile], *, notes: list[str], max_chars: int = 2400) -> str:
    stats = [(f.path, *_patch_stats(f.patch)) for f in kept_files]
    lines = [f"Changed files ({len(stats)}):"]
    lines += [f"- {path} (+{added}/-{deleted})" for path, added, deleted, _ in stats]
    if notes:
        lines.append("Notes: " + "; ".join(notes))
    text = "\n".join(lines)
    if len(text) <= max_chars:
        return text
    suffix = "\n... (truncated)"
    return text[: max(0, max_chars - len(suffix))] + suffix


# --------------------------------------------------------------------------- log skeleton


def _label(start: int, end: int, capture_path: str | None, cap: CaptureSlice | None) -> str:
    """Line-range label for 1-based original lines ``start..end`` (see CaptureSlice for the mapping)."""
    if capture_path is None or cap is None or not cap.truncated:
        return f"[lines {start}-{end}]"
    if end <= cap.head_lines:
        return f"[capture lines {start}-{end}]"
    if start >= cap.tail_orig_start:
        offset = cap.head_lines + cap.banner_lines - (cap.tail_orig_start - 1)
        return f"[capture lines {start + offset}-{end + offset}]"
    return f"[orig lines {start}-{end}; omitted from 500KB capture]"


def _anchor_clusters(lines: list[str], before: int, after: int) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for idx, line in enumerate(lines):
        if not is_failure_line(line):
            continue
        lo, hi = max(0, idx - before), min(len(lines) - 1, idx + after)
        if spans and lo <= spans[-1][1] + 1:
            spans[-1] = (spans[-1][0], max(spans[-1][1], hi))
        else:
            spans.append((lo, hi))
    return spans


def _template_key(lines: list[str], lo: int, hi: int) -> str:
    """Normalize volatile tokens across ``lines[lo : hi + 1]``, preserving locations and error types."""
    body = "\n".join(line.rstrip() for line in lines[lo : hi + 1])
    for rx, repl in _VOLATILE_PATTERNS:
        body = rx.sub(repl, body)
    return body


def _dedupe(lines: list[str], spans: list[tuple[int, int]]) -> list[_Cluster]:
    """Collapse clusters sharing a normalized template key, keeping the first verbatim plus up to 10 extra spans."""
    seen: dict[str, int] = {}
    first_spans: list[tuple[int, int]] = []
    counts: list[int] = []
    extras: list[list[tuple[int, int]]] = []
    for lo, hi in spans:
        key = _template_key(lines, lo, hi)
        if key in seen:
            idx = seen[key]
            counts[idx] += 1
            if len(extras[idx]) < _EXTRA_SPAN_CAP:
                extras[idx].append((lo, hi))
        else:
            seen[key] = len(first_spans)
            first_spans.append((lo, hi))
            counts.append(1)
            extras.append([])
    return [(lo, hi, count, tuple(extra)) for (lo, hi), count, extra in zip(first_spans, counts, extras, strict=True)]


def _line_template_key(line: str) -> str:
    body = line.rstrip()
    for rx, repl in _VOLATILE_PATTERNS:
        body = rx.sub(repl, body)
    return body


def _fold_consecutive_lines(block_lines: list[str]) -> list[str]:
    """Collapse runs of >= 3 consecutive failure lines sharing the same volatile-normalized template."""
    out: list[str] = []
    idx = 0
    total = len(block_lines)
    while idx < total:
        line = block_lines[idx]
        if not is_failure_line(line):
            out.append(line)
            idx += 1
            continue
        key = _line_template_key(line)
        end = idx + 1
        while end < total and is_failure_line(block_lines[end]) and _line_template_key(block_lines[end]) == key:
            end += 1
        if end - idx >= 3:
            out.append(line)
            out.append(f"... (previous line repeated {end - idx - 1} more times)")
        else:
            out.extend(block_lines[idx:end])
        idx = end
    return out


def _render_cluster(lines: list[str], cluster: _Cluster, capture_path: str | None, cap: CaptureSlice | None) -> str:
    lo, hi, repeat, extra_spans = cluster
    header = _label(lo + 1, hi + 1, capture_path, cap)
    if repeat > 1:
        header += f" repeated {repeat} times"
        if extra_spans:
            coords = ", ".join(_label(e_lo + 1, e_hi + 1, capture_path, cap) for e_lo, e_hi in extra_spans)
            header += f"; also at {coords}"
            extra_omitted = (repeat - 1) - len(extra_spans)
            if extra_omitted > 0:
                header += f"; +{extra_omitted} more"
    folded = _fold_consecutive_lines(lines[lo : hi + 1])
    return "\n".join([header, *folded])


def _clip_top_down(rows: list[str], cap_chars: int) -> str:
    kept: list[str] = []
    used = 0
    for i, row in enumerate(rows):  # pragma: no branch - len(block) > cap_chars guarantees a break
        if used + len(row) + 1 > cap_chars:
            kept.append(f"... (+{len(rows) - i} lines omitted)")
            break
        kept.append(row)
        used += len(row) + 1
    return "\n".join(kept)


def _take_lines_within(rows: list[str], budget: int) -> list[str]:
    kept: list[str] = []
    used = 0
    for row in rows:
        cost = len(row) + 1
        if used + cost > budget:
            break
        kept.append(row)
        used += cost
    return kept


def _clip_block(block: str, cap_chars: int) -> str:
    if len(block) <= cap_chars:
        return block
    rows = block.split("\n")
    header, body = rows[0], rows[1:]
    if len(body) <= 2 or cap_chars <= len(header) + 40:
        return _clip_top_down(rows, cap_chars)
    avail = max(0, cap_chars - len(header) - 33)
    head_budget = avail * 3 // 10
    head = _take_lines_within(body, head_budget)
    tail = list(reversed(_take_lines_within(list(reversed(body[len(head) :])), avail - head_budget)))
    omitted = len(body) - len(head) - len(tail)
    if omitted <= 0 or (not head and not tail):
        return _clip_top_down(rows, cap_chars)
    return "\n".join([header, *head, f"... (+{omitted} lines omitted)", *tail])


def _fit_blocks(blocks: list[str], budget_tokens: int) -> tuple[list[str], int]:
    """Keep the final block (stack traces live at the end) plus as many leading blocks as fit."""
    cap_chars = max(1, budget_tokens) * 4
    tail = _clip_block(blocks[-1], cap_chars)
    used = len(tail) + 1
    lead: list[str] = []
    for block in blocks[:-1]:
        if used + len(block) + 1 > cap_chars:
            break
        lead.append(block)
        used += len(block) + 1
    return [*lead, tail], len(blocks) - 1 - len(lead)


def _head_tail_slices(
    lines: list[str], budget_tokens: int, capture_path: str | None, cap: CaptureSlice | None
) -> tuple[list[str], list[str]]:
    total = len(lines)
    if estimate_tokens("\n".join(lines)) <= budget_tokens:
        return [f"{_label(1, total, capture_path, cap)}\n" + "\n".join(lines)], [
            "no failure anchors matched; emitted full log"
        ]
    char_budget = budget_tokens * 4
    head_budget, tail_budget = char_budget // 5, char_budget - char_budget // 5
    head_n = tail_n = used = 0
    for line in lines:  # pragma: no branch - the full text exceeds the budget, so this always breaks
        if used + len(line) + 1 > head_budget:
            break
        used += len(line) + 1
        head_n += 1
    used = 0
    for line in reversed(lines[head_n:]):  # pragma: no branch - head+tail budgets sum to the (exceeded) char budget
        if used + len(line) + 1 > tail_budget:
            break
        used += len(line) + 1
        tail_n += 1
    blocks = []
    if head_n:
        blocks.append(f"{_label(1, head_n, capture_path, cap)}\n" + "\n".join(lines[:head_n]))
    if tail_n:
        blocks.append(f"{_label(total - tail_n + 1, total, capture_path, cap)}\n" + "\n".join(lines[total - tail_n :]))
    return blocks, ["no failure anchors matched; emitted head/tail slices"]


def build_log_skeleton(
    clean_text: str, *, budget_tokens: int, capture_path: str | None, capture_slice: CaptureSlice | None = None
) -> tuple[str, list[str]]:
    """Return ``(skeleton, notes)`` for ANSI-stripped, scrubbed log text."""
    text = normalize_newlines(clean_text)
    if not text.strip():
        return "", []
    lines = text.split("\n")
    notes: list[str] = []
    spans = _anchor_clusters(lines, before=2, after=4)
    if spans:
        clusters = _dedupe(lines, spans)
        blocks = [_render_cluster(lines, c, capture_path, capture_slice) for c in clusters]
        blocks, omitted = _fit_blocks(blocks, budget_tokens)
        if omitted:
            notes.append(f"log skeleton truncated: omitted {omitted} cluster(s) to fit budget")
    else:
        blocks, notes = _head_tail_slices(lines, budget_tokens, capture_path, capture_slice)
    out = "\n\n".join(blocks)
    if capture_path:
        out += f"\n\nRaw scrubbed log: {capture_path}"
    return out, notes


def extract_log_prompt_context(clean_text: str, *, input_budget_tokens: int) -> tuple[str, list[str]]:
    """Error-cluster extract (-4/+8 context) for the LLM prompt; falls back to head/tail truncation."""
    text = normalize_newlines(clean_text)
    if estimate_tokens(text) <= input_budget_tokens:
        return text, []
    lines = text.split("\n")
    spans = _anchor_clusters(lines, before=4, after=8)
    if not spans:
        return truncate_log(text, input_budget_tokens)
    blocks = [f"[lines {lo + 1}-{hi + 1}]\n" + "\n".join(lines[lo : hi + 1]) for lo, hi in spans]
    blocks, omitted = _fit_blocks(blocks, input_budget_tokens)
    notes = [f"log prompt reduced to {len(blocks)} error cluster(s)"]
    if omitted:
        notes.append(f"omitted {omitted} earlier error cluster(s) to fit input budget")
    return "\n\n".join(blocks), notes
