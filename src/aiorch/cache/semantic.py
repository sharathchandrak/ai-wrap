"""Local repo-scoped semantic Q&A cache (Ollama /api/embed + SQLite cosine, D5-safe).

Uses ``nomic-embed-text`` asymmetric prefixes (``search_document: `` when storing,
``search_query: `` when querying), ``num_gpu=0`` on 6 GB profiles to avoid evicting
the resident coder model, and invalidates entries automatically when ``head_sha`` changes.
"""

from __future__ import annotations

import array
import math
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from aiorch.compress.filtering import estimate_tokens
from aiorch.compress.ollama_client import OllamaClient
from aiorch.compress.service import active_profile, make_client
from aiorch.state import gitinfo
from aiorch.state.store import LOCAL_DIR, context_dir
from aiorch.telemetry.db import record_cache_hit

CACHE_SCHEMA = """
CREATE TABLE IF NOT EXISTS qa_cache (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    head_sha TEXT NOT NULL DEFAULT '',
    namespace TEXT NOT NULL DEFAULT 'repo-qa',
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    model TEXT NOT NULL,
    dim INTEGER NOT NULL,
    embedding BLOB NOT NULL,
    tokens_est INTEGER NOT NULL DEFAULT 0,
    hits INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_qa_cache_ns_sha ON qa_cache (namespace, head_sha);
"""

_CACHE_INIT_LOCK = threading.Lock()
_INITIALIZED_CACHE_DBS: set[Path] = set()
DEFAULT_CACHE_THRESHOLD = 0.78


@dataclass
class CacheMatch:
    id: int
    question: str
    answer: str
    score: float
    head_sha: str
    hits: int


def cache_db_path(root: Path) -> Path:
    return context_dir(root) / LOCAL_DIR / "semantic_cache.db"


@contextmanager
def _connect_cache(root: Path) -> Iterator[sqlite3.Connection]:
    resolved = cache_db_path(root).resolve()
    with _CACHE_INIT_LOCK:
        needs_init = (resolved not in _INITIALIZED_CACHE_DBS) or (not resolved.exists())
        resolved.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(resolved, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=10000;")
        if needs_init:
            try:
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.executescript(CACHE_SCHEMA)
                conn.commit()
            except BaseException:
                conn.close()
                raise
            _INITIALIZED_CACHE_DBS.add(resolved)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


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


def _embed_text(
    root: Path,
    text: str,
    *,
    prefix: str,
    client: OllamaClient | None = None,
) -> tuple[list[float], str]:
    profile, _ = active_profile(root)
    owns_client = client is None
    active_client = client or make_client()
    try:
        vectors = active_client.embed(
            model=profile.embed_model,
            inputs=f"{prefix}{text}",
            num_gpu=profile.embed_num_gpu,
        )
    finally:
        if owns_client:
            active_client.close()
    return vectors[0], profile.embed_model


def store_qa(
    root: Path,
    question: str,
    answer: str,
    *,
    namespace: str = "repo-qa",
    head_sha: str | None = None,
    client: OllamaClient | None = None,
) -> int:
    """Embed and store a Q&A pair scoped to the current repository HEAD."""
    q_clean = question.strip()
    a_clean = answer.strip()
    if not q_clean or not a_clean:
        raise ValueError("Both 'question' and 'answer' must be non-empty.")
    vec, model = _embed_text(root, q_clean, prefix="search_document: ", client=client)
    sha = _current_sha(root, head_sha)
    tokens_est = estimate_tokens(q_clean) + estimate_tokens(a_clean)
    with _connect_cache(root) as conn:
        cur = conn.execute(
            "INSERT INTO qa_cache (ts, head_sha, namespace, question, answer, model, dim, embedding, tokens_est)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (
                datetime.now(UTC).isoformat(),
                sha,
                namespace,
                q_clean,
                a_clean,
                model,
                len(vec),
                _pack_vec(vec),
                tokens_est,
            ),
        )
        return int(cur.lastrowid or 0)


def _record_and_return_match(
    root: Path, match_row: sqlite3.Row, score: float, sha: str
) -> CacheMatch:
    new_hits = int(match_row["hits"]) + 1
    with _connect_cache(root) as conn:
        conn.execute("UPDATE qa_cache SET hits = ? WHERE id = ?", (new_hits, int(match_row["id"])))
    record_cache_hit(root, int(match_row["tokens_est"]))
    return CacheMatch(
        id=int(match_row["id"]),
        question=str(match_row["question"]),
        answer=str(match_row["answer"]),
        score=round(score, 4),
        head_sha=sha,
        hits=new_hits,
    )


def lookup_qa(
    root: Path,
    question: str,
    *,
    threshold: float = DEFAULT_CACHE_THRESHOLD,
    namespace: str = "repo-qa",
    head_sha: str | None = None,
    client: OllamaClient | None = None,
) -> CacheMatch | None:
    """Return the best semantic match for ``question`` at current ``head_sha`` if >= threshold."""
    if not cache_db_path(root).exists():
        return None
    q_clean = question.strip()
    if not q_clean:
        return None
    sha = _current_sha(root, head_sha)
    with _connect_cache(root) as conn:
        rows = conn.execute(
            "SELECT id, question, answer, dim, embedding, tokens_est, hits"
            " FROM qa_cache WHERE namespace = ? AND head_sha = ?",
            (namespace, sha),
        ).fetchall()
    if not rows:
        return None

    q_lower = q_clean.lower()
    for row in rows:
        if str(row["question"]).strip().lower() == q_lower:
            return _record_and_return_match(root, row, 1.0, sha)

    q_vec, _ = _embed_text(root, q_clean, prefix="search_query: ", client=client)
    best: tuple[float, sqlite3.Row] | None = None
    for row in rows:
        score = _cosine(q_vec, _unpack_vec(row["embedding"]))
        if best is None or score > best[0]:
            best = (score, row)
    if best is None or best[0] < threshold:
        return None

    best_score, match_row = best
    return _record_and_return_match(root, match_row, best_score, sha)


def cache_stats(root: Path) -> dict:
    sha = _current_sha(root, None)
    if not cache_db_path(root).exists():
        return {"entries": 0, "total_hits": 0, "current_head_sha": sha}
    with _connect_cache(root) as conn:
        row = conn.execute("SELECT COUNT(*) AS entries, COALESCE(SUM(hits), 0) AS hits FROM qa_cache").fetchone()
    return {
        "entries": int(row["entries"]),
        "total_hits": int(row["hits"]),
        "current_head_sha": sha,
    }


def clear_cache(root: Path, *, namespace: str | None = None) -> int:
    if not cache_db_path(root).exists():
        return 0
    with _connect_cache(root) as conn:
        if namespace:
            cur = conn.execute("DELETE FROM qa_cache WHERE namespace = ?", (namespace,))
        else:
            cur = conn.execute("DELETE FROM qa_cache")
        return int(cur.rowcount)
