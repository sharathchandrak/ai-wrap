"""Deterministic diff noise filtering and risk-ranked truncation (pure functions).

Guardrail G1: excludes .ai-context/, lockfiles (including nested monorepo paths),
binary files and .min.* assets, then enforces the input token budget by ranking
files by risk tier (active_working_set -> source -> configs -> tests -> docs)
and truncating per file with explicit omission notes.

This module MUST stay 100% Python standard library: ``aiorch.hooks`` imports
``scrub_secrets`` from it on the IDE hook fast path.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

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


_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")


def strip_ansi(text: str) -> str:
    """Remove ANSI CSI/OSC escape sequences. Always run BEFORE ``scrub_secrets`` (codes can split a secret)."""
    return _ANSI_RE.sub("", text)


def normalize_newlines(text: str) -> str:
    """Map CRLF and bare CR to LF so every line-numbering consumer splits identically on ``"\\n"``."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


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
    kept_paths: list[str] = field(default_factory=list)  # paths whose patches survived max_files + budget
    notes: list[str] = field(default_factory=list)
    input_est_tokens: int = 0
    raw_est_tokens: int = 0  # scrubbed post-exclusion tokens BEFORE max_files capping / truncation
    kept_files: list[DiffFile] = field(default_factory=list)  # all scrubbed post-exclusion files


def truncate_log(text: str, budget_tokens: int) -> tuple[str, list[str]]:
    """Deterministic head(20%)+tail(80%) truncation â€” stack traces live at the end."""
    if estimate_tokens(text) <= budget_tokens:
        return text, []
    char_budget = budget_tokens * 4
    head_chars = char_budget // 5
    tail_chars = char_budget - head_chars
    omitted = len(text) - head_chars - tail_chars
    truncated = text[:head_chars] + f"\n... ({omitted} chars omitted by ai-wrap) ...\n" + text[-tail_chars:]
    return truncated, [f"log truncated: {omitted} middle chars omitted to fit input budget"]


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


def normalize_path(path: str, *, case_fold: bool | None = None, strip_git_prefix: bool = False) -> str:
    """Normalize separators and leading ``./`` (dotfile-safe); optionally strip one git ``a/``/``b/`` prefix."""
    p = path.replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    if strip_git_prefix and p[:2] in ("a/", "b/"):
        p = p[2:]
    fold = (os.name == "nt") if case_fold is None else case_fold
    return (p.casefold() if fold else p) or path


def _normalize_path(path: str) -> str:
    return normalize_path(path, case_fold=False, strip_git_prefix=False)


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
    if posix.suffix.lower() in _CONFIG_SUFFIXES or name.lower().startswith("dockerfile"):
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


_SECRET_NOISE_REASONS = frozenset({"secret/env file", "private key/cert", "secret/credentials file"})
_RENAME_SOURCE_RE = re.compile(r"^(?:rename|copy) from (.+)$")
_HEADER_SOURCE_RE = re.compile(r'^diff --git ("a/.*?"|a/\S+) ')


def diff_source_paths(patch: str) -> list[str]:
    """Pre-image paths of a per-file patch: the ``a/`` header path plus any ``rename/copy from`` source."""
    paths: list[str] = []
    for line in patch.splitlines():
        if line.startswith("@@"):
            break
        header = _HEADER_SOURCE_RE.match(line)
        if header:
            src = _unquote_git_path(header.group(1))
            paths.append(src[2:] if src.startswith("a/") else src)
            continue
        moved = _RENAME_SOURCE_RE.match(line)
        if moved:
            paths.append(_unquote_git_path(moved.group(1)))
    return paths


def _file_noise_reason(f: DiffFile) -> str | None:
    """Exclusion reason checked against the destination AND any rename/copy source path."""
    if f.is_binary:
        return "binary file"
    for candidate in (f.path, *diff_source_paths(f.patch)):
        reason = noise_reason(candidate)
        if reason:
            return reason
    return None


def _split_noise(files: list[DiffFile]) -> tuple[list[DiffFile], list[str]]:
    kept: list[DiffFile] = []
    notes: list[str] = []
    for f in sorted(files, key=lambda f: f.path):
        reason = _file_noise_reason(f)
        if reason is None:
            kept.append(f)
            continue
        label = "<secret file>" if reason in _SECRET_NOISE_REASONS else f.path
        notes.append(f"excluded {label} ({reason})")
    return kept, notes


def _fit_patches(kept: list[DiffFile], input_budget_tokens: int, notes: list[str]) -> list[str]:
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
    return patches


def filter_and_truncate(
    files: list[DiffFile],
    *,
    input_budget_tokens: int = 6000,
    max_files: int = 40,
    working_set: set[str] | None = None,
) -> FilteredDiff:
    ws = {_normalize_path(p) for p in (working_set or set())}
    kept, notes = _split_noise(files)
    kept.sort(key=lambda f: (_priority_tier(f.path, ws), f.path))
    # Scrub BEFORE measuring/truncating so raw_est_tokens, skeletons and captures never see raw secrets.
    scrubbed = [DiffFile(path=f.path, patch=scrub_secrets(f.patch)) for f in kept]
    raw_est_tokens = sum(estimate_tokens(f.patch) for f in scrubbed)

    capped = scrubbed
    if len(capped) > max_files:
        notes.extend(f"omitted {f.path} (over max_files={max_files} cap)" for f in capped[max_files:])
        capped = capped[:max_files]

    patches = _fit_patches(capped, input_budget_tokens, notes)
    text = "\n".join(patches)
    return FilteredDiff(
        text=text,
        kept_paths=[f.path for f in capped[: len(patches)]],
        notes=notes,
        input_est_tokens=estimate_tokens(text),
        raw_est_tokens=raw_est_tokens,
        kept_files=scrubbed,
    )


def _read_first_line(path: Path) -> str | None:
    try:
        with path.open("rb") as fh:
            chunk = fh.read(4096)
        if not chunk:
            return None
        first = chunk.decode("utf-8", errors="strict").splitlines()[0].strip()
        return first or None
    except (OSError, UnicodeDecodeError, ValueError, IndexError):
        return None


def _resolve_git_pointer(base: Path, raw: str | None) -> Path | None:
    if not raw or "\x00" in raw:
        return None
    try:
        candidate = Path(raw)
        if not candidate.is_absolute():
            candidate = base / candidate
        return candidate.resolve()
    except (OSError, ValueError):
        return None


def _worktree_common_git_dir(root: Path) -> Path | None:
    dot_git = root / ".git"
    try:
        is_file = dot_git.is_file()
    except (OSError, ValueError):
        return None
    if not is_file:
        return None
    line = _read_first_line(dot_git)
    if not line or line[:7].lower() != "gitdir:":
        return None
    gitdir = _resolve_git_pointer(root, line[7:].strip())
    if gitdir is None:
        return None
    common_dir = _resolve_git_pointer(gitdir, _read_first_line(gitdir / "commondir"))
    if common_dir is None or common_dir.name != ".git":
        return None
    try:
        return common_dir if common_dir.is_dir() else None
    except (OSError, ValueError):
        return None


def shared_context_root(root: Path) -> Path:
    """Return the main repo root for linked git worktrees with ``.ai-context/``, else ``root``."""
    common_dir = _worktree_common_git_dir(root)
    if common_dir is None:
        return root
    main_root = common_dir.parent
    try:
        if (main_root / ".ai-context").is_dir():
            return main_root
    except (OSError, ValueError):
        pass
    return root


def _is_hex_sha(text: str | None) -> bool:
    return bool(text) and len(text) == 40 and all(ch in "0123456789abcdefABCDEF" for ch in text)


def _resolve_git_dirs(root: Path) -> tuple[Path, Path] | None:
    dot_git = root / ".git"
    try:
        if dot_git.is_dir():
            return dot_git, dot_git
        if not dot_git.is_file():
            return None
    except (OSError, ValueError):
        return None
    line = _read_first_line(dot_git)
    if not line or line[:7].lower() != "gitdir:":
        return None
    gitdir = _resolve_git_pointer(root, line[7:].strip())
    if gitdir is None:
        return None
    common = _resolve_git_pointer(gitdir, _read_first_line(gitdir / "commondir")) or gitdir
    return gitdir, common


def _read_packed_ref(common_dir: Path, ref_name: str) -> str | None:
    packed = common_dir / "packed-refs"
    try:
        if not packed.is_file():
            return None
        for raw in packed.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line or line.startswith(("#", "^")):
                continue
            parts = line.split(" ", 1)
            if len(parts) == 2 and parts[1].strip() == ref_name and _is_hex_sha(parts[0]):
                return parts[0].lower()
    except (OSError, ValueError):
        return None
    return None


def read_git_head_sha(root: Path) -> str | None:
    """Pure-stdlib, zero-subprocess reader for ``HEAD`` across normal repos and linked worktrees."""
    dirs = _resolve_git_dirs(root)
    if dirs is None:
        return None
    git_dir, common_dir = dirs
    head_line = _read_first_line(git_dir / "HEAD")
    if not head_line:
        return None
    if _is_hex_sha(head_line):
        return head_line.lower()
    if not head_line.startswith("ref:") or "\x00" in head_line:
        return None
    ref_name = head_line[4:].strip().replace("\\", "/")
    if not ref_name or ".." in PurePosixPath(ref_name).parts:
        return None
    for base in (git_dir, common_dir):
        val = _read_first_line(base / ref_name)
        if _is_hex_sha(val):
            return val.lower()  # type: ignore[union-attr]
    return _read_packed_ref(common_dir, ref_name)


def normalize_related_files(root: Path, paths: Sequence[str] | None) -> list[str]:
    """Normalize and validate repo-relative file paths for durable cache scoping."""
    if not paths:
        return []
    try:
        resolved_root = root.resolve()
    except (OSError, ValueError):
        return []
    seen: set[str] = set()
    for raw in paths:
        if not isinstance(raw, str) or "\x00" in raw:
            continue
        stripped = raw.strip()
        if not stripped or Path(stripped).is_absolute():
            continue
        norm = normalize_path(stripped, case_fold=False).strip("/")
        if not norm or ".." in PurePosixPath(norm).parts:
            continue
        try:
            if not (resolved_root / norm).resolve().is_relative_to(resolved_root):
                continue
        except (OSError, ValueError):
            continue
        seen.add(norm)
    return sorted(seen)


def hash_repo_file(root: Path, rel: str, *, max_bytes: int = 2_097_152) -> str:
    """Return a deterministic content fingerprint for ``rel`` inside ``root``, failing open to ``<missing>``."""
    if not rel or "\x00" in rel or ".." in PurePosixPath(rel).parts:
        return "<missing>"
    try:
        resolved_root = root.resolve()
        full = (resolved_root / rel).resolve()
        if not full.is_relative_to(resolved_root):
            return "<missing>"
        if full.is_dir():
            return "<dir>"
        if not full.is_file():
            return "<missing>"
        if full.stat().st_size > max_bytes:
            return "<oversized>"
        return f"sha256:{hashlib.sha256(full.read_bytes()).hexdigest()}"
    except (OSError, ValueError):
        return "<missing>"


_GIT_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")


def is_context_only_head_drift(root: Path, from_sha: str, to_sha: str) -> bool:
    """Return True when every file changed between ``from_sha`` and ``to_sha`` lives under ``.ai-context/``."""
    if not from_sha or not to_sha:
        return False
    if from_sha == to_sha:
        return True
    if not _GIT_SHA_RE.fullmatch(from_sha) or not _GIT_SHA_RE.fullmatch(to_sha):
        return False
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
    try:
        proc = subprocess.run(
            ["git", "--no-optional-locks", "diff", "--name-only", from_sha, to_sha],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=1.5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    if proc.returncode != 0:
        return False
    paths = [ln.strip().replace("\\", "/") for ln in proc.stdout.splitlines() if ln.strip()]
    return all(p == ".ai-context" or p.startswith(".ai-context/") for p in paths)


def warm_head_matches(root: Path, warm_head: str, expected_sha: str) -> bool:
    """True when ``warm_head`` matches ``expected_sha`` or drifted only via ``.ai-context/`` commits (D9)."""
    if warm_head == expected_sha:
        return True
    return is_context_only_head_drift(root, warm_head, expected_sha)
