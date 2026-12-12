"""Context-window footprint & bloat monitor for .ai-context/, working set, repo map, and shims (D5-safe)."""

from __future__ import annotations

from pathlib import Path

from aiorch.compress.filtering import estimate_tokens
from aiorch.state.ide_sync import SHIM_TARGETS
from aiorch.state.repomap import build_repo_map
from aiorch.state.store import ARCH_FILE, DECISIONS_FILE, HANDOFF_FILE, STATE_FILE, StateError, context_dir, load_state

DEFAULT_CONTEXT_WINDOW = 200_000


def _measure_file(root: Path, rel_path: str, category: str) -> dict | None:
    target = root / rel_path
    if not target.is_file():
        return None
    text = target.read_text(encoding="utf-8", errors="replace")
    return {
        "name": rel_path,
        "category": category,
        "tokens": estimate_tokens(text),
        "bytes": len(text.encode("utf-8")),
        "missing": False,
    }


def _add_warning(
    warnings: list[str],
    warning_details: list[dict[str, str]],
    *,
    code: str,
    target: str,
    category: str,
    message: str,
) -> None:
    warnings.append(message)
    warning_details.append({"code": code, "target": target, "category": category, "message": message})


def _collect_working_set(root: Path, warnings: list[str], warning_details: list[dict[str, str]]) -> list[dict]:
    items: list[dict] = []
    try:
        state = load_state(root)
    except StateError:
        return items
    for entry in state.active_working_set:
        rel = entry.path.strip()
        if not rel:
            continue
        item = _measure_file(root, rel, "working_set")
        if item is None:
            _add_warning(
                warnings,
                warning_details,
                code="missing_working_set",
                target=rel,
                category="working_set",
                message=f"Active working-set file missing on disk: {rel}",
            )
            items.append({"name": rel, "category": "working_set", "tokens": 0, "bytes": 0, "missing": True})
        else:
            items.append(item)
    return items


def _collect_ai_context(resolved: Path, warnings: list[str], warning_details: list[dict[str, str]]) -> list[dict]:
    ctx = context_dir(resolved)
    if not ctx.is_dir():
        _add_warning(
            warnings,
            warning_details,
            code="missing_context",
            target=".ai-context/",
            category="ai_context",
            message="No .ai-context/ directory found (run `ai-wrap init`).",
        )
        return []
    items: list[dict] = []
    for fname in (HANDOFF_FILE, ARCH_FILE, DECISIONS_FILE, STATE_FILE):
        rel = f".ai-context/{fname}"
        measured = _measure_file(resolved, rel, "ai_context")
        if measured is None:
            continue
        items.append(measured)
        if fname == HANDOFF_FILE and measured["tokens"] > 2500:
            _add_warning(
                warnings,
                warning_details,
                code="handoff_large",
                target=rel,
                category="ai_context",
                message=(
                    f".ai-context/HANDOFF.md is {measured['tokens']} tokens (>2500); "
                    "trim completed steps (`ai-wrap context archive`) or brief."
                ),
            )
        if fname == DECISIONS_FILE and measured["tokens"] > 4000:
            _add_warning(
                warnings,
                warning_details,
                code="decisions_large",
                target=rel,
                category="ai_context",
                message=(
                    f".ai-context/DECISIONS.md is {measured['tokens']} tokens (>4000); "
                    "keep entries concise or run `ai-wrap context archive`."
                ),
            )
    return items


def analyze_context_budget(root: Path, *, window_tokens: int = DEFAULT_CONTEXT_WINDOW) -> dict:
    """Measure active context token footprint against a target context window (zero cloud calls)."""
    if window_tokens <= 0:
        raise ValueError("window_tokens must be positive")
    resolved = root.resolve()
    warnings: list[str] = []
    warning_details: list[dict[str, str]] = []
    items = _collect_ai_context(resolved, warnings, warning_details)
    items.extend(_collect_working_set(resolved, warnings, warning_details))

    repo_map = build_repo_map(resolved)
    if repo_map.est_tokens > 0 and repo_map.files_total > 0:
        items.append(
            {
                "name": f"repo_map ({repo_map.files_included}/{repo_map.files_total} files)",
                "category": "repo_map",
                "tokens": repo_map.est_tokens,
                "bytes": len(repo_map.text.encode("utf-8")),
                "missing": False,
            }
        )

    for target, rel_path in SHIM_TARGETS.items():
        measured = _measure_file(resolved, rel_path, f"ide_shim:{target}")
        if measured is not None:
            items.append(measured)
            if measured["tokens"] > 2000:
                _add_warning(
                    warnings,
                    warning_details,
                    code="shim_large",
                    target=rel_path,
                    category=f"ide_shim:{target}",
                    message=f"{rel_path} is {measured['tokens']} tokens (>2000); review IDE rule/shim bloat.",
                )

    total_tokens = sum(int(i["tokens"]) for i in items)
    util_pct = round((total_tokens / window_tokens) * 100.0, 2)
    if util_pct > 10.0:
        _add_warning(
            warnings,
            warning_details,
            code="high_utilization",
            target="context_window",
            category="context_window",
            message=(
                f"Context footprint uses {util_pct}% of {window_tokens:,} token window (>10%); review largest items."
            ),
        )

    ranked = sorted(items, key=lambda i: int(i["tokens"]), reverse=True)
    return {
        "window_tokens": window_tokens,
        "total_tokens": total_tokens,
        "utilization_pct": util_pct,
        "items": ranked,
        "largest_items": ranked[:5],
        "warnings": warnings,
        "warning_details": warning_details,
    }
