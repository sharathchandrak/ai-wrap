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
_SIG_CLIP_DETAIL = 110
_SIG_CLIP_OVERVIEW = 64
_OVERVIEW_FILE_THRESHOLD = 8
_HOT_FILE_MAX_LINES = 4
_HOT_CLASS_METHODS = 2
_NORMAL_FILE_MAX_LINES = 2
_NORMAL_CLASS_METHODS = 1
_DETAIL_FILE_MAX_LINES = 24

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
_GO_PUBLIC_RE = re.compile(r"^(?:func\s+(?:\([^)]+\)\s*)?|type\s+)[A-Z]")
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


def is_test_path(rel: str) -> bool:
    """Return True if ``rel`` looks like a test file."""
    name = PurePosixPath(rel).name
    return (
        rel.startswith(("tests/", "test/", "__tests__/"))
        or "/tests/" in f"/{rel}"
        or name.startswith("test_")
        or name.endswith("_test.py")
        or ".test." in name
        or ".spec." in name
    )


_is_test_file = is_test_path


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


def _format_py_func(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    indent: str = "",
    *,
    sig_clip: int = _SIG_CLIP_DETAIL,
) -> str:
    prefix = "async def " if isinstance(node, ast.AsyncFunctionDef) else "def "
    args_src = ast.unparse(node.args)
    ret_src = f" -> {ast.unparse(node.returns)}" if node.returns is not None else ""
    sig = _clip(f"{prefix}{node.name}({args_src}){ret_src}", sig_clip)
    return f"{indent}{sig}{_line_suffix(node)}"


def _format_py_class(
    node: ast.ClassDef,
    *,
    max_class_methods: int = _MAX_CLASS_METHODS,
    sig_clip: int = _SIG_CLIP_DETAIL,
) -> list[str]:
    bases = ", ".join(ast.unparse(b) for b in node.bases)
    header_sig = _clip(f"class {node.name}({bases})" if bases else f"class {node.name}", sig_clip)
    lines = [f"{header_sig}{_line_suffix(node)}"]
    methods = [
        child
        for child in node.body
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
        and (not child.name.startswith("_") or child.name in _KEPT_DUNDERS)
    ]
    for m in methods[:max_class_methods]:
        lines.append(_format_py_func(m, indent="  ", sig_clip=sig_clip))
    if len(methods) > max_class_methods:
        lines.append(f"  ... (+{len(methods) - max_class_methods} methods)")
    return lines


def _extract_python_split(
    source: str,
    *,
    max_class_methods: int = _MAX_CLASS_METHODS,
    sig_clip: int = _SIG_CLIP_DETAIL,
) -> tuple[list[str], list[str]]:
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return [], []
    public: list[str] = []
    private: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            formatted = _format_py_class(node, max_class_methods=max_class_methods, sig_clip=sig_clip)
            (private if node.name.startswith("_") else public).extend(formatted)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            formatted_fn = _format_py_func(node, sig_clip=sig_clip)
            (private if node.name.startswith("_") else public).append(formatted_fn)
    return public, private


def _is_public_regex_symbol(suffix: str, cleaned: str) -> bool:
    if suffix == ".go":
        return bool(_GO_PUBLIC_RE.match(cleaned))
    if suffix == ".rs":
        return cleaned.startswith(("pub ", "pub(", "impl ", "impl<"))
    return cleaned.startswith("export ")


def _join_rust_signature(raw_lines: list[str], start_idx: int, initial: str) -> str:
    if initial.count("(") <= initial.count(")"):
        return initial
    parts = [initial]
    balance = initial.count("(") - initial.count(")")
    for nxt in raw_lines[start_idx + 1 : start_idx + 7]:
        chunk = nxt.split("{", 1)[0].strip().rstrip(";")
        if chunk:
            parts.append(chunk)
        balance += nxt.count("(") - nxt.count(")")
        if "{" in nxt or ";" in nxt or balance <= 0:
            break
    joined = re.sub(r"\s+", " ", " ".join(parts)).strip()
    joined = re.sub(r"\(\s+", "(", joined)
    joined = re.sub(r",\s*\)", ")", joined)
    return re.sub(r"\s+\)", ")", joined)


def _symbol_priority(suffix: str, formatted: str) -> int:
    if suffix == ".rs":
        return 0 if re.match(r"^(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:fn|impl|trait)\b", formatted) else 1
    if suffix == ".go":
        return 0 if formatted.startswith("func ") else 1
    if suffix in {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"}:
        if re.match(r"^(?:export\s+(?:default\s+)?)?(?:async\s+function|function|class|const|let)\b", formatted):
            return 0
        return 1
    return 0


def _extract_regex_split(
    source: str,
    pattern: re.Pattern[str],
    suffix: str,
    *,
    sig_clip: int = _SIG_CLIP_DETAIL,
) -> tuple[list[str], list[str]]:
    public: list[str] = []
    private: list[str] = []
    raw_lines = source.splitlines()
    for lineno, raw_line in enumerate(raw_lines, start=1):
        if not pattern.match(raw_line):
            continue
        cleaned = raw_line.split("{", 1)[0].strip().rstrip(";")
        if not cleaned:
            continue
        if suffix == ".rs":
            cleaned = _join_rust_signature(raw_lines, lineno - 1, cleaned)
        formatted = f"{_clip(cleaned, sig_clip)} [L{lineno}]"
        target = public if _is_public_regex_symbol(suffix, cleaned) else private
        target.append(formatted)
    return public, private


def _extract_symbols_split(
    path: Path,
    *,
    max_class_methods: int = _MAX_CLASS_METHODS,
    sig_clip: int = _SIG_CLIP_DETAIL,
) -> tuple[list[str], list[str]]:
    try:
        source = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return [], []
    if "\x00" in source:
        return [], []
    suffix = path.suffix.lower()
    if suffix == ".py":
        return _extract_python_split(source, max_class_methods=max_class_methods, sig_clip=sig_clip)
    if suffix == ".go":
        return _extract_regex_split(source, _GO_SIG_RE, suffix, sig_clip=sig_clip)
    if suffix == ".rs":
        return _extract_regex_split(source, _RUST_SIG_RE, suffix, sig_clip=sig_clip)
    return _extract_regex_split(source, _JS_SIG_RE, suffix, sig_clip=sig_clip)


def _extract_symbols(
    path: Path,
    *,
    max_class_methods: int = _MAX_CLASS_METHODS,
    sig_clip: int = _SIG_CLIP_DETAIL,
) -> list[str]:
    public, private = _extract_symbols_split(path, max_class_methods=max_class_methods, sig_clip=sig_clip)
    return public or private


def _format_capped_file_block(
    rel: str,
    path: Path,
    *,
    max_lines: int,
    max_class_methods: int,
    sig_clip: int,
) -> str | None:
    symbols = _extract_symbols(path, max_class_methods=max_class_methods, sig_clip=sig_clip)
    if not symbols:
        return None
    suffix = path.suffix.lower()
    if len(symbols) > max_lines and suffix != ".py":
        symbols = sorted(symbols, key=lambda s: _symbol_priority(suffix, s))
    shown = symbols[:max_lines]
    extra = len(symbols) - len(shown)
    header = f"{rel}:  # +{extra} more" if extra > 0 else f"{rel}:"
    return "\n".join([header, *(f"  {s}" for s in shown)])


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

    detail_mode = len(candidates) <= _OVERVIEW_FILE_THRESHOLD
    non_test_dirty = {p for p in dirty_paths if not is_test_path(p)}
    hot_set = working_set | (non_test_dirty if len(non_test_dirty) <= 4 else set())
    entries: list[tuple[str, str]] = []
    for rel in candidates:
        if detail_mode:
            max_lines, max_methods, sig_clip = _DETAIL_FILE_MAX_LINES, _MAX_CLASS_METHODS, _SIG_CLIP_DETAIL
        elif rel in hot_set:
            max_lines, max_methods, sig_clip = _HOT_FILE_MAX_LINES, _HOT_CLASS_METHODS, _SIG_CLIP_OVERVIEW
        else:
            max_lines, max_methods, sig_clip = _NORMAL_FILE_MAX_LINES, _NORMAL_CLASS_METHODS, _SIG_CLIP_OVERVIEW
        block = _format_capped_file_block(
            rel,
            resolved / rel,
            max_lines=max_lines,
            max_class_methods=max_methods,
            sig_clip=sig_clip,
        )
        if block is not None:
            entries.append((rel, block))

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
    max_lines = 6 if len(rel_paths) > 1 else 12
    for raw_path in rel_paths:
        rel = normalize_path(raw_path, case_fold=False)
        if not rel or rel in seen:
            continue
        seen.add(rel)
        full = _eligible_snippet_file(resolved, rel)
        if full is None:
            continue
        symbols = _extract_symbols(full, max_class_methods=3, sig_clip=80)
        if not symbols:
            continue
        shown = symbols[:max_lines]
        extra = len(symbols) - len(shown)
        header = f"{rel}:  # +{extra} more" if extra > 0 else f"{rel}:"
        block_lines = [header, *(f"  {s}" for s in shown)]
        block_len = sum(len(line) for line in block_lines) + len(block_lines) - 1
        used_chars += (1 if lines else 0) + block_len
        lines.extend(block_lines)
        if used_chars > max_chars:
            break
    if not lines:
        return ""
    return _clip_lines_to_budget(lines, max_chars)
