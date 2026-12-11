"""Zero-dependency structural repo map (Python AST + regex signatures).

D5-safe: stdlib + local git/state/filtering helpers only; no cloud or proxy imports.
"""

from __future__ import annotations

import ast
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from aiorch.compress.filtering import estimate_tokens, noise_reason, normalize_path
from aiorch.state import gitinfo
from aiorch.state.store import StateError, load_state

DEFAULT_BUDGET_TOKENS = 1200
MIN_BUDGET_TOKENS = 200
MAX_BUDGET_TOKENS = 8000
MAX_FILE_BYTES = 262_144
_MAX_CLASS_METHODS = 15

_SKIP_DIRS = frozenset(
    {
        ".git",
        ".ai-context",
        "node_modules",
        ".venv",
        "venv",
        "dist",
        "build",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        "out",
        "target",
        ".next",
    }
)
_SUPPORTED_SUFFIXES = frozenset({".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".go", ".rs"})
_KEPT_DUNDERS = frozenset({"__init__", "__call__", "__enter__", "__exit__"})

_JS_SIG_RE = re.compile(
    r"^\s*(export\s+(?:default\s+)?)?"
    r"(?:(async\s+function|function)\s+\w+|(class|interface|type|enum)\s+\w+|(?:const|let)\s+\w+\s*=\s*(?:async\s*)?\([^)]*\)\s*=>)"
)
_GO_SIG_RE = re.compile(r"^\s*(func\s+(?:\([^)]+\)\s*)?\w+[^\{]*|type\s+\w+\s+(?:struct|interface))")
_RUST_SIG_RE = re.compile(
    r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:(?:async\s+)?fn\s+\w+[^\{;]*|(?:struct|enum|trait)\s+\w+|impl(?:<[^>]+>)?\s+[^\{]+)"
)


@dataclass
class RepoMapResult:
    text: str
    files_included: int
    files_total: int
    est_tokens: int
    truncated: bool


def _is_eligible(rel: str, norm_prefix: str | None) -> bool:
    posix = PurePosixPath(rel)
    if posix.suffix.lower() not in _SUPPORTED_SUFFIXES:
        return False
    if any(part in _SKIP_DIRS for part in posix.parts):
        return False
    if noise_reason(rel):
        return False
    if norm_prefix and not rel.startswith(norm_prefix):
        return False
    return True


def _walk_files(root: Path) -> list[str]:
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        for fname in filenames:
            full = Path(dirpath) / fname
            found.append(full.relative_to(root).as_posix())
    return found


def _safe_changed_paths(root: Path) -> list[str]:
    try:
        return [c.path for c in gitinfo.changed_files(root) if "D" not in c.status]
    except gitinfo.GitError:
        return []


def _raw_repo_paths(root: Path) -> list[str]:
    if not gitinfo.is_git_repo(root):
        return _walk_files(root)
    raw = gitinfo.tracked_files(root) + _safe_changed_paths(root)
    return raw if raw else _walk_files(root)


def _list_candidate_files(root: Path, prefix: str | None) -> list[str]:
    norm_prefix = normalize_path(prefix, case_fold=False).strip("/") if prefix else None
    seen: set[str] = set()
    candidates: list[str] = []
    for item in _raw_repo_paths(root):
        rel = normalize_path(item, case_fold=False)
        if not rel or rel in seen:
            continue
        seen.add(rel)
        if not _is_eligible(rel, norm_prefix):
            continue
        full = root / rel
        try:
            if full.is_file() and full.stat().st_size <= MAX_FILE_BYTES:
                candidates.append(rel)
        except (OSError, ValueError):
            continue
    return candidates


def _is_test_file(rel: str) -> bool:
    name = PurePosixPath(rel).name
    return (
        rel.startswith(("tests/", "test/", "__tests__/"))
        or "/tests/" in f"/{rel}"
        or name.startswith("test_")
        or name.endswith("_test.py")
        or ".test." in name
        or ".spec." in name
    )


def _rank_key(rel: str, working_set: set[str], dirty_paths: set[str], recent_paths: set[str]) -> tuple[int, str]:
    if rel in working_set:
        return (0, rel)
    if rel in dirty_paths:
        return (1, rel)
    if _is_test_file(rel):
        return (4, rel)
    if rel in recent_paths:
        return (2, rel)
    return (3, rel)


def _clip(text: str, limit: int = 110) -> str:
    compact = " ".join(text.split())
    return compact if len(compact) <= limit else compact[: limit - 3] + "..."


def _line_suffix(node: ast.AST) -> str:
    start = getattr(node, "lineno", None)
    if start is None:
        return ""
    end = getattr(node, "end_lineno", start)
    if isinstance(end, int) and end >= start:
        return f" [L{start}-{end}]"
    return f" [L{start}]"


def _format_py_func(node: ast.FunctionDef | ast.AsyncFunctionDef, indent: str = "") -> str:
    prefix = "async def " if isinstance(node, ast.AsyncFunctionDef) else "def "
    args_src = ast.unparse(node.args)
    ret_src = f" -> {ast.unparse(node.returns)}" if node.returns is not None else ""
    sig = _clip(f"{prefix}{node.name}({args_src}){ret_src}", 110)
    return f"{indent}{sig}{_line_suffix(node)}"


def _format_py_class(node: ast.ClassDef) -> list[str]:
    bases = ", ".join(ast.unparse(b) for b in node.bases)
    header_sig = _clip(f"class {node.name}({bases})" if bases else f"class {node.name}", 110)
    lines = [f"{header_sig}{_line_suffix(node)}"]
    methods = [
        child
        for child in node.body
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
        and (not child.name.startswith("__") or child.name in _KEPT_DUNDERS)
    ]
    for m in methods[:_MAX_CLASS_METHODS]:
        lines.append(_format_py_func(m, indent="  "))
    if len(methods) > _MAX_CLASS_METHODS:
        lines.append(f"  ... (+{len(methods) - _MAX_CLASS_METHODS} methods)")
    return lines


def _extract_python(source: str) -> list[str]:
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    symbols: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            symbols.extend(_format_py_class(node))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            symbols.append(_format_py_func(node))
    return symbols


def _extract_regex(source: str, pattern: re.Pattern[str]) -> list[str]:
    symbols: list[str] = []
    for lineno, raw_line in enumerate(source.splitlines(), start=1):
        if not pattern.match(raw_line):
            continue
        cleaned = raw_line.split("{", 1)[0].strip().rstrip(";")
        if cleaned:
            symbols.append(f"{_clip(cleaned, 110)} [L{lineno}]")
    return symbols


def _extract_symbols(path: Path) -> list[str]:
    try:
        source = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    if "\x00" in source:
        return []
    suffix = path.suffix.lower()
    if suffix == ".py":
        return _extract_python(source)
    if suffix == ".go":
        return _extract_regex(source, _GO_SIG_RE)
    if suffix == ".rs":
        return _extract_regex(source, _RUST_SIG_RE)
    return _extract_regex(source, _JS_SIG_RE)


def _working_set_paths(root: Path) -> set[str]:
    try:
        state = load_state(root)
    except StateError:
        return set()
    return {normalize_path(w.path, case_fold=False) for w in state.active_working_set if w.path}


def _git_hotness_sets(root: Path) -> tuple[set[str], set[str]]:
    if not gitinfo.is_git_repo(root):
        return set(), set()
    dirty = {normalize_path(p, case_fold=False) for p in _safe_changed_paths(root)}
    recent = {normalize_path(p, case_fold=False) for p in gitinfo.recent_touched_files(root, n=5)}
    return dirty, recent


def build_repo_map(
    root: Path, *, budget_tokens: int = DEFAULT_BUDGET_TOKENS, prefix: str | None = None
) -> RepoMapResult:
    """Build a token-budgeted symbol/signature map for supported source files in ``root``."""
    resolved = root.resolve()
    clamped = max(MIN_BUDGET_TOKENS, min(MAX_BUDGET_TOKENS, int(budget_tokens)))
    working_set = _working_set_paths(resolved)
    dirty_paths, recent_paths = _git_hotness_sets(resolved)
    candidates = sorted(
        _list_candidate_files(resolved, prefix),
        key=lambda p: _rank_key(p, working_set, dirty_paths, recent_paths),
    )

    entries: list[tuple[str, str]] = []
    for rel in candidates:
        symbols = _extract_symbols(resolved / rel)
        if symbols:
            entries.append((rel, "\n".join([f"{rel}:", *(f"  {s}" for s in symbols)])))

    total = len(entries)
    prefix_note = f" (prefix: {prefix})" if prefix else ""
    if not entries:
        text = f"# Repo Map (0/0 files, ~10 tokens){prefix_note}\n(no supported symbols found)"
        return RepoMapResult(
            text=text, files_included=0, files_total=0, est_tokens=estimate_tokens(text), truncated=False
        )

    sections: list[str] = []
    used_tokens = 24  # header/footer allowance
    for _rel, block in entries:
        block_tokens = estimate_tokens(block + "\n")
        if sections and used_tokens + block_tokens > clamped:
            break
        sections.append(block)
        used_tokens += block_tokens

    included = len(sections)
    truncated = included < total
    body_text = "\n\n".join(sections)
    footer = f"\n\n... (+{total - included} more file(s) omitted to fit budget_tokens={clamped})" if truncated else ""
    est = estimate_tokens(body_text + footer) + 12
    header = f"# Repo Map ({included}/{total} files, ~{est} tokens){prefix_note}\n\n"
    full_text = header + body_text + footer
    return RepoMapResult(
        text=full_text,
        files_included=included,
        files_total=total,
        est_tokens=estimate_tokens(full_text),
        truncated=truncated,
    )


def _eligible_snippet_file(resolved: Path, rel: str) -> Path | None:
    if not rel or not _is_eligible(rel, None):
        return None
    try:
        full = (resolved / rel).resolve()
        if not full.is_relative_to(resolved):
            return None
        if not full.is_file() or full.stat().st_size > MAX_FILE_BYTES:
            return None
        return full
    except (OSError, ValueError):
        return None


def _clip_lines_to_budget(lines: list[str], max_chars: int) -> str:
    full = "\n".join(lines)
    if len(full) <= max_chars:
        return full
    if max_chars <= 3:
        return ""
    kept: list[str] = []
    used = 0
    limit = max_chars - 4  # room for "\n..."
    for line in lines:
        add_len = len(line) + (1 if kept else 0)
        if used + add_len > limit:
            break
        kept.append(line)
        used += add_len
    while kept and not kept[-1].startswith("  "):
        kept.pop()
    if not kept:
        return full[: max_chars - 3].rstrip() + "..."
    return "\n".join([*kept, "..."])


def build_hot_symbols_snippet(root: Path, rel_paths: Sequence[str], *, max_chars: int = 1200) -> str:
    """Format compact symbol lines with ``[Lstart-Lend]`` anchors for ordered repo-relative paths."""
    if max_chars <= 0:
        return ""
    resolved = root.resolve()
    seen: set[str] = set()
    lines: list[str] = []
    used_chars = 0
    for raw_path in rel_paths:
        rel = normalize_path(raw_path, case_fold=False)
        if not rel or rel in seen:
            continue
        seen.add(rel)
        full = _eligible_snippet_file(resolved, rel)
        if full is None:
            continue
        symbols = _extract_symbols(full)
        if not symbols:
            continue
        block_lines = [f"{rel}:", *(f"  {s}" for s in symbols)]
        block_len = sum(len(line) for line in block_lines) + len(block_lines) - 1
        used_chars += (1 if lines else 0) + block_len
        lines.extend(block_lines)
        if used_chars > max_chars:
            break
    if not lines:
        return ""
    return _clip_lines_to_budget(lines, max_chars)
