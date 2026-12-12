"""Local repo-scoped semantic Q&A cache (Ollama /api/embed + SQLite cosine, D5-safe).

Schema v2 partitions vectors by ``(namespace, head_sha, model, dim, prefix_scheme)``,
applies model-family embedding prefixes, performs metadata-only normalized exact matching,
fails open on offline Ollama after exact matching, and prunes stale commits.
"""

from __future__ import annotations

import array
import math
import re
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

from aiorch.compress.backend import LocalRuntime, canonical_model_id
from aiorch.compress.filtering import estimate_tokens, shared_context_root
from aiorch.compress.ollama_client import OllamaError, canonical_ollama_tag
from aiorch.compress.service import (
    make_client as _service_make_client,
)
from aiorch.compress.service import (
    make_embed_runtime,
    resolve_active_profile,
)
from aiorch.config import GlobalConfig, load_global_config, resolve_embed_runtime
from aiorch.state import gitinfo
from aiorch.state.store import LOCAL_DIR, context_dir
from aiorch.telemetry.db import open_sqlite, record_cache_hit, telemetry_disabled

make_client = _service_make_client
_DEFAULT_MAKE_CLIENT = make_client

CACHE_SCHEMA_VERSION = 2
_CACHE_DDL_STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS qa_cache (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    head_sha TEXT NOT NULL DEFAULT '',
    namespace TEXT NOT NULL DEFAULT 'repo-qa',
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    model TEXT NOT NULL,
    dim INTEGER NOT NULL,
    prefix_scheme TEXT NOT NULL DEFAULT '',
    embedding BLOB NOT NULL,
    tokens_est INTEGER NOT NULL DEFAULT 0,
    hits INTEGER NOT NULL DEFAULT 0
)""",
    "CREATE INDEX IF NOT EXISTS idx_qa_cache_ns_sha ON qa_cache (namespace, head_sha)",
)
CACHE_SCHEMA = ";\n".join(_CACHE_DDL_STATEMENTS)

_CACHE_INIT_LOCK = threading.Lock()
_INITIALIZED_CACHE_DBS: set[Path] = set()
DEFAULT_CACHE_THRESHOLD = 0.78
MAX_CACHE_ROWS = 500
STALE_CACHE_DAYS = 14
_EDGE_PUNCT_RE = re.compile(r"[\s?!.,;:]+$")

_PREFIX_SCHEMES: dict[str, tuple[str, str]] = {
    "nomic": ("search_query: ", "search_document: "),
    "mxbai": ("Represent this sentence for searching relevant passages: ", ""),
    "e5": ("query: ", "passage: "),
    "none": ("", ""),
}


@dataclass
class CacheMatch:
    id: int
    question: str
    answer: str
    score: float
    head_sha: str
    hits: int
    match_type: Literal["exact", "semantic"] = "semantic"
    model: str = ""


def cache_db_path(root: Path) -> Path:
    return context_dir(shared_context_root(root)) / LOCAL_DIR / "semantic_cache.db"


def prefix_scheme_for_model(model: str) -> str:
    """Return prompt-prefix scheme identifier for an embedding model ID."""
    low = model.strip().lower()
    if "nomic-embed" in low:
        return "nomic"
    if "mxbai-embed" in low:
        return "mxbai"
    if "e5-" in low or "/e5" in low:
        return "e5"
    return "none"


def format_embed_input(text: str, *, model: str, is_query: bool) -> str:
    """Prepend embedding-family instruction prefix when defined."""
    scheme = prefix_scheme_for_model(model)
    q_pref, d_pref = _PREFIX_SCHEMES.get(scheme, ("", ""))
    return f"{q_pref if is_query else d_pref}{text}"


def _normalize_question(text: str) -> str:
    collapsed = " ".join(text.lower().split())
    stripped = _EDGE_PUNCT_RE.sub("", collapsed)
    return stripped or collapsed


def _migrate_cache_schema(conn: sqlite3.Connection) -> None:
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(qa_cache)").fetchall()}
    if "prefix_scheme" not in cols:
        conn.execute("ALTER TABLE qa_cache ADD COLUMN prefix_scheme TEXT NOT NULL DEFAULT ''")
    rows = conn.execute("SELECT id, model FROM qa_cache WHERE prefix_scheme = ''").fetchall()
    for row in rows:
        canon = canonical_ollama_tag(str(row["model"]))
        scheme = "nomic" if prefix_scheme_for_model(canon) == "nomic" else "legacy_nomic"
        conn.execute(
            "UPDATE qa_cache SET model = ?, prefix_scheme = ? WHERE id = ?",
            (canon, scheme, int(row["id"])),
        )


def _init_cache_locked(conn: sqlite3.Connection) -> None:
    cur_ver = int(conn.execute("PRAGMA user_version;").fetchone()[0])
    if cur_ver >= CACHE_SCHEMA_VERSION:
        return
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("BEGIN IMMEDIATE")
    try:
        for statement in _CACHE_DDL_STATEMENTS:
            conn.execute(statement)
        _migrate_cache_schema(conn)
        conn.execute(f"PRAGMA user_version = {CACHE_SCHEMA_VERSION};")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


@contextmanager
def _connect_cache(root: Path) -> Iterator[sqlite3.Connection]:
    with open_sqlite(
        cache_db_path(root),
        _init_cache_locked,
        initialized=_INITIALIZED_CACHE_DBS,
        thread_lock=_CACHE_INIT_LOCK,
    ) as conn:
        yield conn


def _pack_vec(vec: list[float]) -> bytes:
    return array.array("f", vec).tobytes()


def _unpack_vec(blob: bytes) -> array.array:
    arr = array.array("f")
    arr.frombytes(blob)
    return arr


def _cosine(a: list[float], b: array.array) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    dot = math.fsum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(math.fsum(x * x for x in a))
    nb = math.sqrt(math.fsum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def _current_sha(root: Path, head_sha: str | None) -> str:
    if head_sha is not None:
        return head_sha
    if gitinfo.is_git_repo(root):
        return gitinfo.head_sha(root) or ""
    return ""


def _safe_embed_profile(root: Path, cfg: GlobalConfig | None = None) -> tuple[str, int | None]:
    _, profile, _ = resolve_active_profile(root, global_cfg=cfg)
    return profile.embed_model, profile.embed_num_gpu


def _safe_embed_identity(root: Path, cfg: GlobalConfig | None = None) -> tuple[str, str, int | None, str, str]:
    """Return `(raw_model, canon_model, num_gpu, scheme, eff_backend)`, or `'exact_only'` when disabled."""
    active_cfg = cfg or load_global_config()
    spec = resolve_embed_runtime(active_cfg)
    if spec is None:
        return "", "exact_only", None, "exact_only", "none"
    eff_backend, _, _ = spec
    raw_model, num_gpu = _safe_embed_profile(root, active_cfg)
    canon_model = canonical_model_id(raw_model, eff_backend)
    return raw_model, canon_model, num_gpu, prefix_scheme_for_model(canon_model), eff_backend


def _resolve_embed_client(
    client: LocalRuntime | None,
    cfg: GlobalConfig,
) -> tuple[str, LocalRuntime, bool] | None:
    if client is not None:
        caps = getattr(client, "capabilities", None)
        spec = resolve_embed_runtime(cfg)
        eff_backend = getattr(caps, "backend", None) or (spec[0] if spec is not None else "ollama")
        return str(eff_backend), client, False
    if make_client is not _DEFAULT_MAKE_CLIENT:
        patched = make_client()
        if patched is None:
            return None
        caps = getattr(patched, "capabilities", None)
        return str(getattr(caps, "backend", "ollama")), patched, True
    built = make_embed_runtime(cfg)
    if built is None:
        return None
    eff_backend, active = built
    return eff_backend, active, True


def _try_embed_text(
    root: Path,
    text: str,
    *,
    is_query: bool,
    client: LocalRuntime | None = None,
    cfg: GlobalConfig | None = None,
) -> tuple[list[float], str, str] | None:
    active_cfg = cfg or load_global_config()
    resolved = _resolve_embed_client(client, active_cfg)
    if resolved is None:
        return None
    eff_backend, active_client, owns_client = resolved
    raw_model, num_gpu = _safe_embed_profile(root, active_cfg)
    try:
        effective_model = raw_model
        if eff_backend == "openai_compat":
            ensure_fn = getattr(active_client, "ensure_model", None)
            if callable(ensure_fn):
                effective_model = ensure_fn(raw_model) or raw_model
        canon_model = canonical_model_id(effective_model, eff_backend)
        scheme = prefix_scheme_for_model(canon_model)
        formatted = format_embed_input(text, model=canon_model, is_query=is_query)
        vectors = active_client.embed(model=effective_model, inputs=formatted, num_gpu=num_gpu)
    finally:
        if owns_client:
            active_client.close()
    return vectors[0], canon_model, scheme


def _embed_text(
    root: Path,
    text: str,
    *,
    is_query: bool,
    client: LocalRuntime | None = None,
) -> tuple[list[float], str, str]:
    embedded = _try_embed_text(root, text, is_query=is_query, client=client)
    if embedded is None:
        raise OllamaError("Local embedding runtime is disabled.")
    return embedded


def store_qa(
    root: Path,
    question: str,
    answer: str,
    *,
    namespace: str = "repo-qa",
    head_sha: str | None = None,
    client: LocalRuntime | None = None,
) -> int:
    """Embed and store a Q&A pair scoped to HEAD, model, and prefix_scheme, with bounded pruning."""
    q_clean = question.strip()
    a_clean = answer.strip()
    if not q_clean or not a_clean:
        raise ValueError("Both 'question' and 'answer' must be non-empty.")
    embedded = _try_embed_text(root, q_clean, is_query=False, client=client)
    if embedded is None:
        vec: list[float] = []
        canon_model = "exact_only"
        scheme = "exact_only"
    else:
        vec, canon_model, scheme = embedded
    sha = _current_sha(root, head_sha)
    tokens_est = estimate_tokens(q_clean) + estimate_tokens(a_clean)
    now = datetime.now(UTC)
    with _connect_cache(root) as conn:
        cur = conn.execute(
            "INSERT INTO qa_cache"
            " (ts, head_sha, namespace, question, answer, model, dim, prefix_scheme, embedding, tokens_est)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                now.isoformat(),
                sha,
                namespace,
                q_clean,
                a_clean,
                canon_model,
                len(vec),
                scheme,
                _pack_vec(vec),
                tokens_est,
            ),
        )
        inserted_id = int(cur.lastrowid or 0)
        if sha:
            cutoff_iso = (now - timedelta(days=STALE_CACHE_DAYS)).isoformat()
            conn.execute("DELETE FROM qa_cache WHERE head_sha != ? AND ts < ?", (sha, cutoff_iso))
        conn.execute(
            "DELETE FROM qa_cache WHERE id NOT IN (SELECT id FROM qa_cache ORDER BY id DESC LIMIT ?)",
            (MAX_CACHE_ROWS,),
        )
        return inserted_id


def _record_and_return_match(
    root: Path,
    match_row: sqlite3.Row,
    score: float,
    sha: str,
    *,
    match_type: Literal["exact", "semantic"] = "semantic",
) -> CacheMatch:
    row_id = int(match_row["id"])
    if telemetry_disabled():
        new_hits = int(match_row["hits"])
    else:
        with _connect_cache(root) as conn:
            updated = conn.execute(
                "UPDATE qa_cache SET hits = hits + 1 WHERE id = ? RETURNING hits", (row_id,)
            ).fetchone()
        new_hits = int(updated["hits"]) if updated is not None else int(match_row["hits"]) + 1
        if (context_dir(root) / "SESSION_STATE.json").is_file():
            record_cache_hit(root, int(match_row["tokens_est"]))
    return CacheMatch(
        id=row_id,
        question=str(match_row["question"]),
        answer=str(match_row["answer"]),
        score=round(score, 4),
        head_sha=sha,
        hits=new_hits,
        match_type=match_type,
        model=str(match_row["model"]),
    )


def _best_semantic_match(
    vec_rows: list[sqlite3.Row],
    q_vec: list[float],
    threshold: float,
) -> tuple[float, sqlite3.Row] | None:
    best: tuple[float, sqlite3.Row] | None = None
    for row in vec_rows:
        score = _cosine(q_vec, _unpack_vec(row["embedding"]))
        if best is None or score > best[0]:
            best = (score, row)
    if best is None or best[0] < threshold:
        return None
    return best


def lookup_qa(
    root: Path,
    question: str,
    *,
    threshold: float = DEFAULT_CACHE_THRESHOLD,
    namespace: str = "repo-qa",
    head_sha: str | None = None,
    client: LocalRuntime | None = None,
) -> CacheMatch | None:
    """Return normalized exact or partitioned cosine match for ``question``, failing open offline."""
    if not cache_db_path(root).exists():
        return None
    q_clean = question.strip()
    if not q_clean:
        return None
    sha = _current_sha(root, head_sha)
    q_norm = _normalize_question(q_clean)
    with _connect_cache(root) as conn:
        meta_rows = conn.execute(
            "SELECT id, question, answer, model, dim, prefix_scheme, tokens_est, hits"
            " FROM qa_cache WHERE namespace = ? AND head_sha = ? ORDER BY id DESC",
            (namespace, sha),
        ).fetchall()
    if not meta_rows:
        return None

    for row in meta_rows:
        if _normalize_question(str(row["question"])) == q_norm:
            return _record_and_return_match(root, row, 1.0, sha, match_type="exact")

    try:
        embedded = _try_embed_text(root, q_clean, is_query=True, client=client)
    except OllamaError:
        return None
    if embedded is None:
        return None
    q_vec, canon_model, scheme = embedded

    with _connect_cache(root) as conn:
        vec_rows = conn.execute(
            "SELECT id, question, answer, model, dim, prefix_scheme, embedding, tokens_est, hits"
            " FROM qa_cache"
            " WHERE namespace = ? AND head_sha = ? AND model = ? AND dim = ? AND prefix_scheme = ?"
            " ORDER BY id DESC",
            (namespace, sha, canon_model, len(q_vec), scheme),
        ).fetchall()

    best = _best_semantic_match(vec_rows, q_vec, threshold)
    if best is None:
        return None

    best_score, match_row = best
    return _record_and_return_match(root, match_row, best_score, sha, match_type="semantic")


def cache_stats(root: Path, *, cfg: GlobalConfig | None = None) -> dict[str, object]:
    sha = _current_sha(root, None)
    active_cfg = cfg or load_global_config()
    _, active_model, _, scheme, _ = _safe_embed_identity(root, active_cfg)
    if not cache_db_path(root).exists():
        return {
            "entries": 0,
            "total_hits": 0,
            "current_head_sha": sha,
            "active_model": active_model,
            "prefix_scheme": scheme,
            "active_partition_entries": 0,
            "stale_entries": 0,
            "partitions": [],
        }
    with _connect_cache(root) as conn:
        row = conn.execute("SELECT COUNT(*) AS entries, COALESCE(SUM(hits), 0) AS hits FROM qa_cache").fetchone()
        part_rows = conn.execute(
            "SELECT model, dim, prefix_scheme, COUNT(*) AS entries, COALESCE(SUM(hits), 0) AS hits"
            " FROM qa_cache GROUP BY model, dim, prefix_scheme ORDER BY entries DESC, model"
        ).fetchall()
        active_row = conn.execute(
            "SELECT COUNT(*) AS c FROM qa_cache WHERE head_sha = ? AND model = ? AND prefix_scheme = ?",
            (sha, active_model, scheme),
        ).fetchone()
        stale_count = (
            int(conn.execute("SELECT COUNT(*) AS c FROM qa_cache WHERE head_sha != ?", (sha,)).fetchone()["c"])
            if sha
            else 0
        )
    return {
        "entries": int(row["entries"]),
        "total_hits": int(row["hits"]),
        "current_head_sha": sha,
        "active_model": active_model,
        "prefix_scheme": scheme,
        "active_partition_entries": int(active_row["c"]) if active_row else 0,
        "stale_entries": stale_count,
        "partitions": [
            {
                "model": str(r["model"]),
                "dim": int(r["dim"]),
                "prefix_scheme": str(r["prefix_scheme"]),
                "entries": int(r["entries"]),
                "hits": int(r["hits"]),
            }
            for r in part_rows
        ],
    }


def clear_cache(
    root: Path,
    *,
    namespace: str | None = None,
    stale_only: bool = False,
    model: str | None = None,
    cfg: GlobalConfig | None = None,
) -> int:
    if not cache_db_path(root).exists():
        return 0
    clauses: list[str] = []
    params: list[object] = []
    if stale_only:
        sha = _current_sha(root, None)
        if not sha:
            return 0
        clauses.append("head_sha != ?")
        params.append(sha)
    if namespace:
        clauses.append("namespace = ?")
        params.append(namespace)
    if model:
        clauses.append("model = ?")
        if model == "exact_only":
            params.append("exact_only")
        else:
            active_cfg = cfg or load_global_config()
            spec = resolve_embed_runtime(active_cfg)
            eff_backend = spec[0] if spec is not None else active_cfg.local_runtime.backend
            params.append(canonical_model_id(model, "ollama" if eff_backend == "none" else eff_backend))
    where_sql = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    with _connect_cache(root) as conn:
        cur = conn.execute(f"DELETE FROM qa_cache{where_sql}", tuple(params))
        return int(cur.rowcount)
