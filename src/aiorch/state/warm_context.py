"""Lock-guarded, zero-LLM warm mid-feature context packet builder.

Persists ``.ai-context/local/warm_context.json`` with deterministic diff
skeletons, ``[Lstart-Lend]`` hot symbol coordinates, dirty file stat
fingerprints, and read-only HEAD-valid Q&A topics.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
from datetime import UTC, datetime
from pathlib import Path

from aiorch.compress.diff_compressor import collect_diff
from aiorch.compress.filtering import (
    filter_and_truncate,
    hash_repo_file,
    noise_reason,
    normalize_path,
    read_git_head_sha,
    scrub_secrets,
    shared_context_root,
    split_diff,
    warm_head_matches,
)
from aiorch.compress.service import CompressorInputError
from aiorch.compress.skeleton import build_diff_skeleton
from aiorch.config import atomic_write_text, file_lock
from aiorch.state import gitinfo
from aiorch.state.repomap import build_hot_symbols_snippet, is_test_path
from aiorch.state.schema import FileChange
from aiorch.state.store import LOCAL_DIR, STATE_FILE, StateError, context_dir, load_state

SCHEMA_VERSION = 1
_MAX_DIRTY_FILES = 40
_MAX_UNTRACKED_LINES = 20
_TRUNCATION_SUFFIX = "\n... (warm truncated)"


def warm_context_path(root: Path) -> Path:
    """Return path to ``.ai-context/local/warm_context.json``."""
    return context_dir(root) / LOCAL_DIR / "warm_context.json"


def _dirty_entry_drifted(root: Path, item: object) -> bool:
    if not isinstance(item, dict):
        return True
    rel = str(item.get("path") or "").strip()
    if not rel:
        return True
    try:
        st = os.stat(root / rel)
    except (OSError, ValueError):
        return True
    return not stat.S_ISREG(st.st_mode) or st.st_mtime_ns != item.get("mtime_ns") or st.st_size != item.get("size")


def _count_valid_topics(raw: object) -> int:
    if not isinstance(raw, list):
        return 0
    return sum(1 for t in raw if isinstance(t, dict) and "id" in t and str(t.get("question") or "").strip())


def warm_context_summary(root: Path, *, fallback_head_sha: str = "") -> dict[str, object]:
    """Return read-only freshness and size metadata for ``warm_context.json`` (0-subprocess)."""
    empty: dict[str, object] = {
        "exists": False,
        "stale": None,
        "head_match": None,
        "generated_at": "",
        "hot_symbols_count": 0,
        "hot_symbols_chars": 0,
        "cached_qa_topics_count": 0,
        "dirty_files_count": 0,
    }
    wpath = warm_context_path(root)
    if not wpath.is_file():
        return empty
    try:
        data = json.loads(wpath.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return empty
    if not isinstance(data, dict):
        return empty

    expected_sha = read_git_head_sha(root) or fallback_head_sha
    warm_head = str(data.get("head_sha") or "")
    head_match = warm_head_matches(root, warm_head, expected_sha)
    dirty_files = data.get("dirty_files")
    dirty_drifted = (not isinstance(dirty_files, list)) or any(_dirty_entry_drifted(root, item) for item in dirty_files)
    watched_files = data.get("watched_files")
    watched_drifted = (
        False
        if watched_files is None
        else ((not isinstance(watched_files, list)) or any(_dirty_entry_drifted(root, item) for item in watched_files))
    )
    stale = (not head_match) or dirty_drifted or watched_drifted
    hot_symbols = str(data.get("hot_symbols") or "").strip()
    hot_symbols_count = sum(1 for line in hot_symbols.splitlines() if line.startswith("  ") and line.strip())
    return {
        "exists": True,
        "stale": stale,
        "head_match": head_match,
        "generated_at": str(data.get("generated_at") or ""),
        "hot_symbols_count": hot_symbols_count,
        "hot_symbols_chars": len(hot_symbols),
        "cached_qa_topics_count": _count_valid_topics(data.get("cached_qa_topics")),
        "dirty_files_count": len(dirty_files) if isinstance(dirty_files, list) else 0,
    }


def _collect_dirty_stats(root: Path, changes: list[FileChange]) -> list[dict[str, object]]:
    stats: list[dict[str, object]] = []
    for change in changes:
        if "D" in change.status:
            continue
        rel = normalize_path(change.path, case_fold=False)
        if not rel:
            continue
        full = root / rel
        try:
            if not full.is_file():
                continue
            st = full.stat()
        except (OSError, ValueError):
            continue
        stats.append(
            {
                "path": rel,
                "status": change.status.strip() or "??",
                "mtime_ns": st.st_mtime_ns,
                "size": st.st_size,
            }
        )
    return stats


def compute_dirty_state(root: Path) -> tuple[str, str, list[dict[str, object]]]:
    """Compute ``(head_sha, dirty_hash, dirty_file_stats)`` for ``root``."""
    if not gitinfo.is_git_repo(root):
        return "", "", []
    sha = gitinfo.head_sha(root) or ""
    try:
        changes = gitinfo.changed_files(root)
    except gitinfo.GitError:
        changes = []
    sorted_changes = sorted(changes, key=lambda c: (normalize_path(c.path, case_fold=False), c.status))
    stats = _collect_dirty_stats(root, sorted_changes[:_MAX_DIRTY_FILES])
    digest_payload = {
        "status": [(c.status, normalize_path(c.path, case_fold=False)) for c in sorted_changes],
        "stats": [(s["path"], s["mtime_ns"], s["size"]) for s in stats],
    }
    dirty_hash = hashlib.sha256(json.dumps(digest_payload, separators=(",", ":")).encode("utf-8")).hexdigest()
    return sha, dirty_hash, stats


def _is_topic_row_fresh(
    root: Path,
    head_sha: str,
    row_sha: str,
    raw_related: object,
    raw_hashes: object,
    hash_cache: dict[str, str],
) -> bool:
    try:
        related = json.loads(str(raw_related or "[]"))
        hashes = json.loads(str(raw_hashes or "{}"))
    except ValueError:
        related, hashes = [], {}
    if isinstance(related, list) and related and isinstance(hashes, dict) and hashes:
        for rel in related:
            if not isinstance(rel, str) or not rel:
                continue
            rec = hashes.get(rel)
            if rec in ("<dir>", "<oversized>") or not isinstance(rec, str):
                if not head_sha or row_sha != head_sha:
                    return False
                continue
            cur = hash_cache.get(rel)
            if cur is None:
                cur = hash_repo_file(root, rel)
                hash_cache[rel] = cur
            if cur != rec:
                return False
        return True
    return bool(head_sha) and row_sha == head_sha


def _read_cached_qa_topics(root: Path, head_sha: str, limit: int = 5) -> list[dict[str, object]]:
    db = context_dir(shared_context_root(root)) / LOCAL_DIR / "semantic_cache.db"
    if not db.is_file():
        return []
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=0.3)
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(qa_cache)").fetchall()}
        if "related_files" in cols and "file_hashes" in cols:
            rows = conn.execute(
                "SELECT id, question, head_sha, related_files, file_hashes"
                " FROM qa_cache ORDER BY hits DESC, id DESC LIMIT 100"
            ).fetchall()
            topics: list[dict[str, object]] = []
            hash_cache: dict[str, str] = {}
            for row_id, question, row_sha, raw_rel, raw_hashes in rows:
                if _is_topic_row_fresh(root, head_sha, str(row_sha or ""), raw_rel, raw_hashes, hash_cache):
                    topics.append({"id": int(row_id), "question": scrub_secrets(str(question))})
                    if len(topics) >= limit:
                        break
            return topics
        if not head_sha:
            return []
        rows = conn.execute(
            "SELECT id, question FROM qa_cache WHERE head_sha = ? ORDER BY hits DESC, id DESC LIMIT ?",
            (head_sha, limit),
        ).fetchall()
        return [{"id": int(r[0]), "question": scrub_secrets(str(r[1]))} for r in rows]
    except (sqlite3.Error, OSError, ValueError):
        return []
    finally:
        if conn is not None:
            conn.close()


def _untracked_lines(changes: list[FileChange], listed: set[str], skeleton: str) -> list[str]:
    lines: list[str] = []
    extra = 0
    for change in sorted(changes, key=lambda c: normalize_path(c.path, case_fold=False)):
        if change.status.strip() != "??":
            continue
        rel = normalize_path(change.path, case_fold=False)
        if not rel or noise_reason(rel) is not None:
            continue
        if rel in listed or f"- {rel} (" in skeleton:
            continue
        if len(lines) < _MAX_UNTRACKED_LINES:
            lines.append(f"+ {rel} (untracked)")
        else:
            extra += 1
    if extra:
        lines.append(f"... (+{extra} more untracked)")
    return lines


def _build_dirty_diff_skeleton(root: Path, changes: list[FileChange]) -> str:
    if not changes:
        return ""
    try:
        raw = collect_diff(root)
    except (gitinfo.GitError, CompressorInputError):
        raw = ""
    skeleton = ""
    listed: set[str] = set()
    if raw.strip():
        filtered = filter_and_truncate(split_diff(raw), input_budget_tokens=1500, max_files=20)
        if filtered.kept_files:
            skeleton = build_diff_skeleton(
                filtered.kept_files, notes=filtered.notes, capture_path=None, budget_tokens=500
            )
            listed = {f.path for f in filtered.kept_files}
    untracked = _untracked_lines(changes, listed, skeleton)
    parts = [part for part in (skeleton, "\n".join(untracked)) if part]
    return scrub_secrets("\n".join(parts)) if parts else ""


def _is_fresh_snapshot(wpath: Path, head_sha: str, dirty_hash: str) -> bool:
    if not wpath.is_file():
        return False
    try:
        data = json.loads(wpath.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (
        isinstance(data, dict)
        and data.get("schema_version") == SCHEMA_VERSION
        and data.get("head_sha") == head_sha
        and data.get("dirty_hash") == dirty_hash
    )


def _recent_source_paths(root: Path) -> list[str]:
    if not gitinfo.is_git_repo(root):
        return []
    recent = [normalize_path(p, case_fold=False) for p in gitinfo.recent_touched_files(root, n=5)]
    deduped = list(dict.fromkeys(p for p in recent if p))
    return sorted(deduped, key=lambda p: 1 if is_test_path(p) else 0)


def _collect_watched_stats(
    root: Path, paths: list[str], *, exclude: set[str], limit: int = 20
) -> list[dict[str, object]]:
    stats: list[dict[str, object]] = []
    seen: set[str] = set()
    for raw_path in paths:
        rel = normalize_path(raw_path, case_fold=False)
        if not rel or "\x00" in rel or rel in exclude or rel in seen:
            continue
        seen.add(rel)
        full = root / rel
        try:
            if not full.is_file():
                continue
            st = full.stat()
        except (OSError, ValueError):
            continue
        stats.append({"path": rel, "mtime_ns": st.st_mtime_ns, "size": st.st_size})
        if len(stats) >= limit:
            break
    return stats


def _ordered_hot_paths(root: Path, stats: list[dict[str, object]]) -> list[str]:
    try:
        state = load_state(root)
        ws_paths = [normalize_path(w.path, case_fold=False) for w in state.active_working_set if w.path]
    except StateError:
        ws_paths = []
    dirty_paths = [str(s["path"]) for s in stats if s.get("path")]
    ordered = list(dict.fromkeys([*ws_paths, *dirty_paths]))
    return ordered or _recent_source_paths(root)


def refresh_warm_context(root: Path, *, force: bool = False) -> Path | None:
    """Build and atomically persist ``warm_context.json`` under a dedicated file lock."""
    if not (context_dir(root) / STATE_FILE).is_file():
        return None
    wpath = warm_context_path(root)
    head_sha, dirty_hash, _ = compute_dirty_state(root)
    if not force and _is_fresh_snapshot(wpath, head_sha, dirty_hash):
        return wpath

    lock_path = context_dir(root) / LOCAL_DIR / "warm_context.lock"
    with file_lock(lock_path):
        head_sha, dirty_hash, stats = compute_dirty_state(root)
        if not force and _is_fresh_snapshot(wpath, head_sha, dirty_hash):
            return wpath
        try:
            changes = gitinfo.changed_files(root) if gitinfo.is_git_repo(root) else []
        except gitinfo.GitError:
            changes = []
        hot_paths = _ordered_hot_paths(root, stats)
        watched_candidates = hot_paths
        hot_symbols = scrub_secrets(build_hot_symbols_snippet(root, hot_paths, max_chars=1200))
        if not hot_symbols:
            recent_paths = _recent_source_paths(root)
            hot_symbols = scrub_secrets(build_hot_symbols_snippet(root, recent_paths, max_chars=1200))
            watched_candidates = recent_paths
        dirty_set = {str(s["path"]) for s in stats if s.get("path")}
        watched_files = _collect_watched_stats(root, watched_candidates, exclude=dirty_set)
        diff_skeleton = _build_dirty_diff_skeleton(root, changes)
        cached_topics = _read_cached_qa_topics(root, head_sha, limit=5)
        payload = {
            "schema_version": SCHEMA_VERSION,
            "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "head_sha": head_sha,
            "dirty_hash": dirty_hash,
            "dirty_files": stats,
            "watched_files": watched_files,
            "diff_skeleton": diff_skeleton,
            "hot_symbols": hot_symbols,
            "cached_qa_topics": cached_topics,
        }
        atomic_write_text(wpath, json.dumps(payload, indent=2) + "\n")
    return wpath


def _clip_warm_text(text: str, max_chars: int) -> str:
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    if max_chars <= len(_TRUNCATION_SUFFIX):
        return _TRUNCATION_SUFFIX.lstrip("\n")[:max_chars]
    budget = max_chars - len(_TRUNCATION_SUFFIX)
    kept: list[str] = []
    used = 0
    for line in text.splitlines():
        add_len = len(line) + (1 if kept else 0)
        if used + add_len > budget:
            break
        kept.append(line)
        used += add_len
    if not kept:
        return text[:budget].rstrip() + _TRUNCATION_SUFFIX
    return "\n".join(kept) + _TRUNCATION_SUFFIX


def format_warm_block(payload: dict, *, stale: bool = False, max_chars: int = 2800) -> str:
    """Format a warm context payload into a bounded plain-text prompt section."""
    if max_chars <= 0 or not isinstance(payload, dict):
        return ""
    sections: list[str] = []
    hot_symbols = str(payload.get("hot_symbols") or "").strip()
    if hot_symbols:
        sections.append(f"Hot symbols:\n{hot_symbols}")
    diff_skeleton = str(payload.get("diff_skeleton") or "").strip()
    if diff_skeleton:
        sections.append(f"Uncommitted diff skeleton:\n{diff_skeleton}")
    topics = payload.get("cached_qa_topics") or []
    topic_lines = [
        f"- #{t['id']}: {t['question']}"
        for t in topics
        if isinstance(t, dict) and "id" in t and str(t.get("question") or "").strip()
    ]
    if topic_lines:
        sections.append("Warm Q&A cache topics:\n" + "\n".join(topic_lines))

    if not sections:
        return ""
    header = "Warm mid-feature context:"
    if stale:
        header = f"{header}\n[stale warm snapshot \u2014 verify lines]"
    full = "\n\n".join([header, *sections]) if sections else header
    return _clip_warm_text(full, max_chars)
