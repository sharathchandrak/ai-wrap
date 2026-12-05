"""Deterministic diff noise filtering and per-file truncation (pure functions).

Guardrail G1: excludes .ai-context/, lockfiles, binary files and .min.* assets,
then enforces the input token budget by truncating per file (sorted by path)
with explicit omission notes. Same input -> byte-identical output.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

NOISE_EXACT = {"uv.lock", "package-lock.json", "pnpm-lock.yaml", "yarn.lock"}
NOISE_PATTERNS = [
    (re.compile(r"(^|/)\.ai-context(/|$)"), "ai-wrap state"),
    (re.compile(r"\.min\.(js|css)$"), "minified asset"),
]


def estimate_tokens(text: str) -> int:
    """Cheap deterministic estimate (~4 chars/token). No tokenizer dependency."""
    return math.ceil(len(text) / 4)


@dataclass
class DiffFile:
    path: str
    patch: str
    is_binary: bool = False


@dataclass
class FilteredDiff:
    text: str
    kept_paths: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    input_est_tokens: int = 0


def split_diff(diff_text: str) -> list[DiffFile]:
    """Split a unified diff into per-file chunks on 'diff --git' boundaries."""
    files: list[DiffFile] = []
    current: list[str] = []
    path = ""

    def flush() -> None:
        nonlocal current, path
        if current and path:
            patch = "\n".join(current).rstrip() + "\n"
            # Line-anchored detection: source code that merely *mentions* these
            # markers (e.g. this module's own tests) must not count as binary.
            binary = any(
                line == "GIT binary patch" or (line.startswith("Binary files ") and line.endswith(" differ"))
                for line in patch.splitlines()
            )
            files.append(DiffFile(path=path, patch=patch, is_binary=binary))
        current = []

    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            flush()
            match = re.match(r'diff --git a/(.*?) b/(.*)$', line)
            path = match.group(2) if match else line
        current.append(line)
    flush()
    return files


def noise_reason(path: str) -> str | None:
    if path in NOISE_EXACT:
        return "lockfile"
    for pattern, reason in NOISE_PATTERNS:
        if pattern.search(path):
            return reason
    return None


def _truncate_patch(patch: str, token_share: int) -> tuple[str, int]:
    """Keep diff headers + as many body lines as fit the share. Returns (text, omitted_lines)."""
    char_cap = token_share * 4
    lines = patch.splitlines()
    kept: list[str] = []
    used = 0
    for idx, line in enumerate(lines):
        is_header = idx < 6 and not line.startswith(("+", "-", " ", "@"))
        if used + len(line) + 1 > char_cap and not is_header:
            omitted = len(lines) - idx
            kept.append(f"... (+{omitted} lines truncated by ai-wrap)")
            return "\n".join(kept) + "\n", omitted
        kept.append(line)
        used += len(line) + 1
    return patch, 0


def filter_and_truncate(
    files: list[DiffFile], *, input_budget_tokens: int = 6000, max_files: int = 40
) -> FilteredDiff:
    notes: list[str] = []
    kept: list[DiffFile] = []
    for f in sorted(files, key=lambda f: f.path):
        reason = "binary file" if f.is_binary else noise_reason(f.path)
        if reason:
            notes.append(f"excluded {f.path} ({reason})")
        else:
            kept.append(f)
    if len(kept) > max_files:
        for f in kept[max_files:]:
            notes.append(f"omitted {f.path} (over max_files={max_files} cap)")
        kept = kept[:max_files]

    total = sum(estimate_tokens(f.patch) for f in kept)
    patches: list[str] = []
    if total > input_budget_tokens and kept:
        share = max(150, input_budget_tokens // len(kept))
        for f in kept:
            if estimate_tokens(f.patch) > share:
                text, omitted = _truncate_patch(f.patch, share)
                patches.append(text)
                if omitted:
                    notes.append(f"truncated {f.path} ({omitted} lines) to fit input budget")
            else:
                patches.append(f.patch)
    else:
        patches = [f.patch for f in kept]

    # Hard guarantee: drop trailing files (deterministic order) until under budget.
    while patches and estimate_tokens("\n".join(patches)) > input_budget_tokens:
        dropped = kept[len(patches) - 1]
        notes.append(f"omitted {dropped.path} (input budget exhausted)")
        patches.pop()

    text = "\n".join(patches)
    return FilteredDiff(
        text=text,
        kept_paths=[f.path for f in kept[: len(patches)]],
        notes=notes,
        input_est_tokens=estimate_tokens(text),
    )
