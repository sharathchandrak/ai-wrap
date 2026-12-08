"""Deterministic diff noise filtering and risk-ranked truncation (pure functions).

Guardrail G1: excludes .ai-context/, lockfiles (including nested monorepo paths),
binary files and .min.* assets, then enforces the input token budget by ranking
files by risk tier (active_working_set -> source -> configs -> tests -> docs)
and truncating per file with explicit omission notes.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath

NOISE_EXACT = {
    "uv.lock",
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "Cargo.lock",
    "poetry.lock",
    "Pipfile.lock",
    "composer.lock",
    "Gemfile.lock",
}
NOISE_PATTERNS = [
    (re.compile(r"(^|/)\.ai-context(/|$)"), "ai-wrap state"),
    (re.compile(r"\.min\.(js|css)$"), "minified asset"),
    (re.compile(r"(^|/)\.env(?:\.(?!example$|sample$|template$)[^/]+)?$", re.IGNORECASE), "secret/env file"),
    (re.compile(r"\.(pem|key|p12|pfx|jks)$", re.IGNORECASE), "private key/cert"),
    (re.compile(r"(^|/)([^/]*secret[^/]*|credentials\.json)$", re.IGNORECASE), "secret/credentials file"),
]

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"), "[REDACTED_KEY]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"), "[REDACTED]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{20,}"), "[REDACTED]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{20,}"), "[REDACTED]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED]"),
    (re.compile(r"\bBearer\s+[A-Za-z0-9._-]{16,}", re.IGNORECASE), "Bearer [REDACTED]"),
    (re.compile(r"://[^/\s:@]+:[^/\s@]+@"), "://[REDACTED]@"),
    (
        re.compile(
            r"\b([A-Z0-9_]*(?:API_KEY|SECRET|TOKEN|PASSWORD)[A-Z0-9_]*)\s*([:=])\s*['\"]?[^\s'\"#]{8,}['\"]?",
            re.IGNORECASE,
        ),
        r"\1\2[REDACTED]",
    ),
)


def scrub_secrets(text: str) -> str:
    """Redact common API keys, private keys, auth headers, and credential URIs."""
    cleaned = text
    for pattern, repl in _SECRET_PATTERNS:
        cleaned = pattern.sub(repl, cleaned)
    return cleaned

_CONFIG_SUFFIXES = {".toml", ".json", ".yaml", ".yml", ".ini", ".cfg", ".sql"}
_DOC_SUFFIXES = {".md", ".txt", ".rst", ".snap"}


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


def _unquote_git_path(raw: str) -> str:
    if len(raw) >= 2 and raw.startswith('"') and raw.endswith('"'):
        inner = raw[1:-1]
        return inner.replace('\\"', '"').replace("\\\\", "\\")
    return raw


def _parse_diff_header_path(line: str) -> str:
    match = re.match(r'^diff --git (?:"a/.*?"|a/\S+) ("b/.*"|b/.*)$', line)
    if match:
        target = _unquote_git_path(match.group(1))
        return target[2:] if target.startswith("b/") else target
    fallback = re.match(r"diff --git a/(.*?) b/(.*)$", line)
    return fallback.group(2) if fallback else line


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
            path = _parse_diff_header_path(line)
        current.append(line)
    flush()
    return files


def noise_reason(path: str) -> str | None:
    if PurePosixPath(path).name in NOISE_EXACT:
        return "lockfile"
    for pattern, reason in NOISE_PATTERNS:
        if pattern.search(path):
            return reason
    return None


def _normalize_path(path: str) -> str:
    norm = path.replace("\\", "/").lstrip("./")
    return norm or path


def _priority_tier(path: str, working_set: set[str]) -> int:
    norm = _normalize_path(path)
    if norm in working_set:
        return 0
    posix = PurePosixPath(norm)
    name = posix.name
    if norm.startswith("docs/") or posix.suffix.lower() in _DOC_SUFFIXES:
        return 4
    if (
        norm.startswith(("tests/", "test/", "__tests__/"))
        or "/tests/" in f"/{norm}"
        or name.startswith("test_")
        or name.endswith("_test.py")
        or ".test." in name
        or ".spec." in name
    ):
        return 3
    if posix.suffix.lower() in _CONFIG_SUFFIXES or name.startswith("Dockerfile"):
        return 2
    return 1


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
    files: list[DiffFile],
    *,
    input_budget_tokens: int = 6000,
    max_files: int = 40,
    working_set: set[str] | None = None,
) -> FilteredDiff:
    ws = {_normalize_path(p) for p in (working_set or set())}
    notes: list[str] = []
    kept: list[DiffFile] = []
    for f in sorted(files, key=lambda f: f.path):
        reason = "binary file" if f.is_binary else noise_reason(f.path)
        if reason:
            notes.append(f"excluded {f.path} ({reason})")
        else:
            kept.append(f)

    kept.sort(key=lambda f: (_priority_tier(f.path, ws), f.path))
    if len(kept) > max_files:
        notes.extend(f"omitted {f.path} (over max_files={max_files} cap)" for f in kept[max_files:])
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

    # Hard guarantee: drop trailing (lowest-priority) files until under budget.
    while patches and estimate_tokens("\n".join(patches)) > input_budget_tokens:
        dropped = kept[len(patches) - 1]
        notes.append(f"omitted {dropped.path} (input budget exhausted)")
        patches.pop()

    text = scrub_secrets("\n".join(patches))
    return FilteredDiff(
        text=text,
        kept_paths=[f.path for f in kept[: len(patches)]],
        notes=notes,
        input_est_tokens=estimate_tokens(text),
    )
