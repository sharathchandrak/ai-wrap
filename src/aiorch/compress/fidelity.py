"""Deterministic fidelity gate for optional local-LLM overlays (pure validators, no LLM-as-judge).

Every check runs BEFORE budget trimming. Each returns ``(warnings, rule_codes)``: ``warnings`` are
human-readable (shown to the caller), ``rule_codes`` are bounded identifiers safe to persist in telemetry.
"""

from __future__ import annotations

import re

from aiorch.compress.filtering import DiffFile, _unquote_git_path, normalize_path
from aiorch.compress.schemas import DiffSummary, LogSummary
from aiorch.compress.skeleton import is_failure_line

_RENAME_FROM_RE = re.compile(r"^rename from (.+)$", re.MULTILINE)
_CLASS_RE = re.compile(r"(?<![A-Za-z0-9_])([A-Z][A-Za-z0-9_]*(?:Error|Exception))\b")
_CODE_RE = re.compile(r"\b(E\d{4}|TS\d{4}|[A-Z]{1,3}\d{3,4})\b")
_IGNORED_CODE_RE = re.compile(r"^(?:SHA\d+|ES20\d\d|UTF\d+|ISO\d+|RFC\d+|PY3\d\d|PEP\d+|WIN\d+|ARM\d+|AMD\d+)$")
_RUST_TEST_RE = re.compile(r"^\s*test\s+(\S+)\s+\.\.\.\s+FAILED\b")
_ERR_CODE_RE = re.compile(r"\b(ERR_[A-Z0-9_]+)\b")
_NODE_RE = re.compile(r"(?:\bFAILED|\bFAIL|--- FAIL:)\s+(\S+)")
_NON_FAILURE_SEVERITIES = frozenset({"info", "ok", "pass", "none", "success", "unknown", "low", ""})


def extract_rename_sources(kept_files: list[DiffFile]) -> set[str]:
    """Old names of renamed files, so an overlay citing a pre-rename path is still grounded."""
    sources: set[str] = set()
    for f in kept_files:
        for match in _RENAME_FROM_RE.finditer(f.patch):
            sources.add(_unquote_git_path(match.group(1)))
    return sources


def extract_error_signatures(clean_log: str) -> set[str]:
    """Primary failure tokens (error classes, compiler/linter codes, failing test nodes, panics)."""
    signatures: set[str] = set()
    for line in clean_log.splitlines():
        if not is_failure_line(line):
            continue
        signatures.update(_CLASS_RE.findall(line))
        signatures.update(c for c in _CODE_RE.findall(line) if not _IGNORED_CODE_RE.match(c))
        signatures.update(_RUST_TEST_RE.findall(line))
        signatures.update(_ERR_CODE_RE.findall(line))
        signatures.update(_NODE_RE.findall(line))
        if "panic:" in line or "panicked at" in line:
            signatures.add("panic")
    return signatures


def check_diff_fidelity(
    summary: DiffSummary,
    valid_paths: list[str] | set[str],
    *,
    raw_est_tokens: int,
    pre_trim_overlay_tokens: int,
    case_fold: bool | None = None,
) -> tuple[list[str], list[str]]:
    warnings: list[str] = []
    codes: list[str] = []
    valid = {normalize_path(p, case_fold=case_fold) for p in valid_paths}
    if valid and not summary.files:
        warnings.append("missing_files: overlay lists no changed files")
        codes.append("missing_files")
    for digest in summary.files:
        plain = normalize_path(digest.path, case_fold=case_fold)
        git_stripped = normalize_path(digest.path, case_fold=case_fold, strip_git_prefix=True)
        if plain not in valid and git_stripped not in valid:
            warnings.append(f"hallucinated_path: {digest.path}")
            if "hallucinated_path" not in codes:
                codes.append("hallucinated_path")
    if pre_trim_overlay_tokens >= raw_est_tokens:
        warnings.append(f"no_net_reduction: overlay {pre_trim_overlay_tokens} >= raw {raw_est_tokens} tokens")
        codes.append("no_net_reduction")
    return warnings, codes


def _mentions_signature(summary: LogSummary, signatures: set[str]) -> bool:
    haystack = " ".join(f"{h.cause} {h.evidence}" for h in summary.root_causes).lower()
    return any(sig.lower() in haystack for sig in signatures)


def check_log_fidelity(
    summary: LogSummary,
    *,
    error_signatures: set[str],
    exit_code: int | None = None,
    raw_est_tokens: int,
    pre_trim_overlay_tokens: int,
) -> tuple[list[str], list[str]]:
    warnings: list[str] = []
    codes: list[str] = []
    if error_signatures and not _mentions_signature(summary, error_signatures):
        warnings.append("missing_error_signature: overlay cites none of the log's primary error signatures")
        codes.append("missing_error_signature")
    if exit_code is not None and exit_code != 0:
        if summary.severity.strip().lower() in _NON_FAILURE_SEVERITIES:
            warnings.append(f"exit_code_polarity: exit {exit_code} labeled '{summary.severity.strip()}'")
            codes.append("exit_code_polarity")
        if not summary.root_causes:
            warnings.append("missing_root_causes: non-zero exit but no root causes reported")
            codes.append("missing_root_causes")
    if pre_trim_overlay_tokens >= raw_est_tokens:
        warnings.append(f"no_net_reduction: overlay {pre_trim_overlay_tokens} >= raw {raw_est_tokens} tokens")
        codes.append("no_net_reduction")
    return warnings, codes
