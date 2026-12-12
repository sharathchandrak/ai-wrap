from __future__ import annotations

import array
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

import aiorch.cache.semantic as semmod
from aiorch.cache.semantic import (
    DEFAULT_CACHE_THRESHOLD,
    MAX_CACHE_ROWS,
    cache_db_path,
    cache_stats,
    clear_cache,
    lookup_qa,
    store_qa,
)
from aiorch.cli import app
from aiorch.compress.backend import OpenAICompatBackend
from aiorch.compress.ollama_client import ModelNotFoundError, OllamaClient, OllamaError, canonical_ollama_tag
from aiorch.config import save_local_runtime, save_profile_selection
from aiorch.state.store import init_context
from aiorch.status import roi_metrics
from aiorch.telemetry.db import daily_savings, db_path
from tests.conftest import run_git


def test_ollama_embed_prefixes_num_gpu_and_404() -> None:
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        if body["model"] == "missing":
            return httpx.Response(404, json={"error": "not found"})
        return httpx.Response(200, json={"embeddings": [[0.6, 0.8, 0.0]]})

    client = OllamaClient(transport=httpx.MockTransport(handler))
    vecs = client.embed(model="nomic-embed-text", inputs="search_query: hi", num_gpu=0)
    assert len(vecs) == 1 and pytest.approx(vecs[0][0]) == 0.6
    assert seen[0]["options"] == {"num_gpu": 0}

    with pytest.raises(ModelNotFoundError):
        client.embed(model="missing", inputs="x")
    client.close()


def test_semantic_cache_hit_miss_sha_invalidation_and_roi(git_repo: Path) -> None:
    init_context(git_repo)
    seen_inputs: list[tuple[str, int | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        inp = str(body["input"])
        seen_inputs.append((inp, (body.get("options") or {}).get("num_gpu")))
        if "auth" in inp:
            vec = [1.0, 0.0, 0.0]
        else:
            vec = [0.0, 1.0, 0.0]
        return httpx.Response(200, json={"embeddings": [vec]})

    client = OllamaClient(transport=httpx.MockTransport(handler))
    row_id = store_qa(git_repo, "How does auth work?", "It uses local credentials.env", client=client)
    assert row_id >= 1
    assert seen_inputs[-1] == ("search_document: How does auth work?", 0)  # 6gb profile pins num_gpu=0

    # Hit for semantically aligned query
    hit = lookup_qa(git_repo, "Explain auth flow", threshold=0.9, client=client)
    assert hit is not None
    assert hit.answer == "It uses local credentials.env"
    assert hit.hits == 1
    assert seen_inputs[-1] == ("search_query: Explain auth flow", 0)

    # Miss for unrelated query
    assert lookup_qa(git_repo, "Database schema", threshold=0.9, client=client) is None

    # Verify daily rollup + roi_metrics recorded the hit
    roi = roi_metrics(git_repo)
    assert roi["cache_hits"] == 1
    assert roi["cache_tokens_saved"] > 0
    assert daily_savings(git_repo)[0]["cache_hits"] == 1

    # Commit advances HEAD: unscoped entry becomes soft-stale by default and misses when include_stale=False
    (git_repo / "app.py").write_text("print('v2')\n", encoding="utf-8")
    run_git(git_repo, "add", "app.py")
    run_git(git_repo, "commit", "-m", "chore: advance head")
    soft = lookup_qa(git_repo, "Explain auth flow", threshold=0.9, client=client)
    assert soft is not None
    assert soft.stale is True
    assert soft.stale_reason == "head_changed"
    assert soft.stale_hint
    assert lookup_qa(git_repo, "Explain auth flow", threshold=0.9, include_stale=False, client=client) is None

    stats = cache_stats(git_repo)
    assert stats["entries"] == 1 and stats["total_hits"] == 2
    assert stats["stale_entries"] == 1 and stats["fresh_entries"] == 0
    assert clear_cache(git_repo) == 1
    assert cache_stats(git_repo)["entries"] == 0
    client.close()


def test_cache_lookup_cli_renders_hit_without_literal_markup(git_repo: Path, monkeypatch) -> None:
    from aiorch.cache.semantic import CacheMatch

    monkeypatch.setattr(
        "aiorch.cli.lookup_qa",
        lambda root, q, threshold=0.88, namespace="repo-qa": CacheMatch(
            id=1, question=q, answer="Value [keep-brackets]", score=0.95, head_sha="abc", hits=1
        ),
    )
    res = CliRunner().invoke(app, ["cache", "lookup", "What is x?", "--path", str(git_repo)])
    assert res.exit_code == 0, res.output
    assert "HIT" in res.output
    assert "[green]" not in res.output
    assert "Value [keep-brackets]" in res.output


def test_exact_match_fast_path_skips_embed_and_default_threshold(git_repo: Path) -> None:
    init_context(git_repo)
    assert DEFAULT_CACHE_THRESHOLD == 0.78
    embed_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal embed_calls
        embed_calls += 1
        return httpx.Response(200, json={"embeddings": [[1.0, 0.0, 0.0]]})

    client = OllamaClient(transport=httpx.MockTransport(handler))
    store_qa(git_repo, "What is ping?", "ping returns pong", client=client)
    assert embed_calls == 1

    # Exact case-insensitive match returns score=1.0 without calling /api/embed
    hit = lookup_qa(git_repo, "  what is ping? ", client=client)
    assert hit is not None
    assert hit.score == 1.0
    assert hit.answer == "ping returns pong"
    assert embed_calls == 1
    client.close()


def test_canonical_ollama_tag_and_client_validation() -> None:
    assert canonical_ollama_tag("") == ""
    assert canonical_ollama_tag("llama3.2") == "llama3.2:latest"
    assert canonical_ollama_tag("llama3.2:3b") == "llama3.2:3b"
    assert canonical_ollama_tag("localhost:5000/org/model") == "localhost:5000/org/model:latest"
    assert canonical_ollama_tag("hf.co/org/model@sha256:abc") == "hf.co/org/model@sha256:abc"
    assert canonical_ollama_tag("/models/coder.gguf") == "/models/coder.gguf"

    def bad_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b'{"embeddings": [[1.0, NaN]]}',
            headers={"content-type": "application/json"},
        )

    with OllamaClient(transport=httpx.MockTransport(bad_handler)) as bad_client:
        with pytest.raises(OllamaError):
            bad_client.embed(model="m", inputs="x")

    def invalid_vec_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"embeddings": [["not-a-number"]]})

    with OllamaClient(transport=httpx.MockTransport(invalid_vec_handler)) as bad_client2:
        with pytest.raises(OllamaError):
            bad_client2.embed(model="m", inputs="x")


def test_v1_to_v2_migration_branch_coverage_and_rollback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(semmod, "_INITIALIZED_CACHE_DBS", set())
    p = cache_db_path(tmp_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    blob = array.array("f", [1.0, 0.0, 0.0]).tobytes()
    with sqlite3.connect(p) as conn:
        conn.execute(
            "CREATE TABLE qa_cache (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL,"
            " head_sha TEXT NOT NULL DEFAULT '', namespace TEXT NOT NULL DEFAULT 'repo-qa',"
            " question TEXT NOT NULL, answer TEXT NOT NULL, model TEXT NOT NULL,"
            " dim INTEGER NOT NULL, embedding BLOB NOT NULL, tokens_est INTEGER NOT NULL DEFAULT 0,"
            " hits INTEGER NOT NULL DEFAULT 0)"
        )
        conn.execute(
            "INSERT INTO qa_cache (ts, head_sha, namespace, question, answer, model, dim, embedding, tokens_est)"
            " VALUES ('t1', '', 'repo-qa', 'Q1', 'A1', 'nomic-embed-text', 3, ?, 10)",
            (blob,),
        )
        conn.execute(
            "INSERT INTO qa_cache (ts, head_sha, namespace, question, answer, model, dim, embedding, tokens_est)"
            " VALUES ('t2', '', 'repo-qa', 'Q2', 'A2', 'mxbai-embed-large', 3, ?, 10)",
            (blob,),
        )
        conn.execute("PRAGMA user_version = 1")

    stats = cache_stats(tmp_path)
    assert stats["entries"] == 2
    parts = {(pt["model"], pt["prefix_scheme"]) for pt in stats["partitions"]}
    assert ("nomic-embed-text:latest", "nomic") in parts
    assert ("mxbai-embed-large:latest", "legacy_nomic") in parts

    # Idempotency check on already-v3 DB
    with sqlite3.connect(p) as conn:
        conn.row_factory = sqlite3.Row
        semmod._migrate_cache_schema(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3

    # Failure during migration rolls back user_version
    def boom(_conn: sqlite3.Connection) -> None:
        raise RuntimeError("cache migration failed")

    with sqlite3.connect(p) as conn:
        conn.execute("PRAGMA user_version = 1")
    monkeypatch.setattr(semmod, "_INITIALIZED_CACHE_DBS", set())
    monkeypatch.setattr(semmod, "_migrate_cache_schema", boom)
    with pytest.raises(RuntimeError, match="cache migration failed"):
        with semmod._connect_cache(tmp_path):
            pass
    with sqlite3.connect(p) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1


def test_offline_exact_operator_safety_fail_open_and_session_gate(tmp_path: Path) -> None:
    empty_stats = cache_stats(tmp_path)
    assert empty_stats["entries"] == 0 and empty_stats["stale_entries"] == 0

    def ok_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"embeddings": [[1.0, 0.0]]})

    with OllamaClient(transport=httpx.MockTransport(ok_handler)) as client:
        store_qa(tmp_path, "How do we run pytest?", "uv run pytest", head_sha="", client=client)
        store_qa(tmp_path, "!flag", "negated flag", head_sha="", client=client)
        store_qa(tmp_path, "C++", "cpp info", head_sha="", client=client)

    def offline_handler(_req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline")

    with OllamaClient(transport=httpx.MockTransport(offline_handler)) as down_client:
        hit = lookup_qa(tmp_path, "how do we run pytest", head_sha="", client=down_client)
        assert hit is not None and hit.match_type == "exact" and hit.answer == "uv run pytest"
        # No SESSION_STATE.json -> telemetry.db must NOT be created by record_cache_hit()
        assert not db_path(tmp_path).exists()

        # Code operators must NOT collide on normalized exact match and must fail open to None offline
        assert lookup_qa(tmp_path, "flag", head_sha="", client=down_client) is None
        assert lookup_qa(tmp_path, "C#", head_sha="", client=down_client) is None
        assert lookup_qa(tmp_path, "completely unrelated", head_sha="", client=down_client) is None


def test_partition_isolation_model_prefixes_and_pruning(git_repo: Path) -> None:
    init_context(git_repo)
    seen: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        seen.append(str(body["input"]))
        return httpx.Response(200, json={"embeddings": [[1.0, 0.0]]})

    with OllamaClient(transport=httpx.MockTransport(handler)) as client:
        store_qa(git_repo, "Auth flow", "A_nomic", client=client)
        assert seen[-1].startswith("search_document: ")

        save_profile_selection("6gb", embed_model="mxbai-embed-large", set_default=False)
        assert lookup_qa(git_repo, "Explain auth", threshold=0.5, client=client) is None
        assert seen[-1].startswith("Represent this sentence for searching relevant passages: ")

        store_qa(git_repo, "Explain auth", "A_mxbai", client=client)
        mxbai_hit = lookup_qa(git_repo, "auth detail", threshold=0.5, client=client)
        assert mxbai_hit is not None and mxbai_hit.answer == "A_mxbai" and mxbai_hit.model == "mxbai-embed-large:latest"

        save_profile_selection("6gb", embed_model="custom/e5-small", set_default=False)
        store_qa(git_repo, "E5 q", "A_e5", client=client)
        assert seen[-1].startswith("passage: ")
        assert clear_cache(git_repo, model="mxbai-embed-large") == 1

    # Inject stale >14-day old row + verify stale pruning & clear_cache(stale_only=True)
    with semmod._connect_cache(git_repo) as conn:
        old_ts = (datetime.now(UTC) - timedelta(days=20)).isoformat()
        blob = array.array("f", [1.0, 0.0]).tobytes()
        conn.execute(
            "INSERT INTO qa_cache (ts, head_sha, namespace, question, answer, model, dim, prefix_scheme, embedding)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (old_ts, "old_sha", "repo-qa", "old?", "old", "custom/e5-small:latest", 2, "e5", blob),
        )
        conn.execute(
            "INSERT INTO qa_cache (ts, head_sha, namespace, question, answer, model, dim, prefix_scheme, embedding)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (
                datetime.now(UTC).isoformat(),
                "recent_old",
                "repo-qa",
                "recent?",
                "r",
                "custom/e5-small:latest",
                2,
                "e5",
                blob,
            ),
        )
    assert cache_stats(git_repo)["stale_entries"] == 2
    with OllamaClient(transport=httpx.MockTransport(handler)) as client:
        store_qa(git_repo, "New Q", "New A", client=client)
    assert cache_stats(git_repo)["stale_entries"] == 1
    assert clear_cache(git_repo, stale_only=True) == 1
    assert MAX_CACHE_ROWS == 500


def test_exact_only_cache_when_embeddings_disabled(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    init_context(git_repo)
    called = {"n": 0}
    for cls_name in ("OllamaBackend", "OpenAICompatBackend"):
        monkeypatch.setattr(
            f"aiorch.compress.service.{cls_name}",
            lambda *a, **kw: called.__setitem__("n", called["n"] + 1),
        )

    for mode in ({"backend": "none", "embed_backend": "same"}, {"backend": "ollama", "embed_backend": "disabled"}):
        save_local_runtime(**mode)
        row_id = store_qa(git_repo, "What is port?", "8787")
        assert row_id > 0
        stats = cache_stats(git_repo)
        assert stats["active_model"] == "exact_only"
        assert stats["prefix_scheme"] == "exact_only"

        exact = lookup_qa(git_repo, "  what IS port?! ")
        assert exact is not None and exact.match_type == "exact" and exact.answer == "8787"
        assert lookup_qa(git_repo, "something completely different") is None
        assert called["n"] == 0
        assert clear_cache(git_repo, model="exact_only") >= 1


def test_split_embed_no_token_leak_and_openai_compat_partition_alignment(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    init_context(git_repo)
    monkeypatch.setenv("LOCAL_LLM_KEY", "secret-token")
    save_local_runtime(
        backend="openai_compat",
        base_url="http://127.0.0.1:8080",
        api_key_env="LOCAL_LLM_KEY",
        embed_backend="openai_compat",
        embed_base_url="http://127.0.0.1:8081",
    )
    from aiorch.compress.service import make_embed_runtime

    built = make_embed_runtime()
    assert built is not None
    eff_backend, runtime = built
    assert eff_backend == "openai_compat"
    assert isinstance(runtime, OpenAICompatBackend)
    assert "authorization" not in {k.lower() for k in runtime._client.headers}
    runtime.close()

    # Single-model resolution via /v1/models aligns both store_qa and lookup_qa partitions
    seen_inputs: list[tuple[str, str]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "nomic-embed-text-v1.5.gguf"}]})
        body = json.loads(req.content)
        seen_inputs.append((str(body["model"]), str(body["input"])))
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.8, 0.6]}]})

    with OpenAICompatBackend("http://127.0.0.1:8081", transport=httpx.MockTransport(handler)) as emb_client:
        store_qa(git_repo, "How does proxy bind?", "Loopback only.", client=emb_client)
        hit = lookup_qa(git_repo, "proxy binding details?", threshold=0.5, client=emb_client)
    assert hit is not None and hit.match_type == "semantic" and hit.model == "nomic-embed-text-v1.5.gguf"
    assert seen_inputs[0] == ("nomic-embed-text-v1.5.gguf", "search_document: How does proxy bind?")
    assert seen_inputs[1] == ("nomic-embed-text-v1.5.gguf", "search_query: proxy binding details?")
    assert clear_cache(git_repo, model="nomic-embed-text-v1.5.gguf") == 1


def test_v2_to_v3_migration_and_rollback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(semmod, "_INITIALIZED_CACHE_DBS", set())
    p = cache_db_path(tmp_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    blob = array.array("f", [1.0, 0.0]).tobytes()
    with sqlite3.connect(p) as conn:
        conn.execute(
            "CREATE TABLE qa_cache (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL,"
            " head_sha TEXT NOT NULL DEFAULT '', namespace TEXT NOT NULL DEFAULT 'repo-qa',"
            " question TEXT NOT NULL, answer TEXT NOT NULL, model TEXT NOT NULL,"
            " dim INTEGER NOT NULL, prefix_scheme TEXT NOT NULL DEFAULT '',"
            " embedding BLOB NOT NULL, tokens_est INTEGER NOT NULL DEFAULT 0,"
            " hits INTEGER NOT NULL DEFAULT 0)"
        )
        conn.execute(
            "INSERT INTO qa_cache (ts, head_sha, namespace, question, answer, model, dim, prefix_scheme, embedding)"
            " VALUES ('t1', '', 'repo-qa', 'Q', 'A', 'nomic-embed-text:latest', 2, 'nomic', ?)",
            (blob,),
        )
        conn.execute("PRAGMA user_version = 2")

    stats = cache_stats(tmp_path)
    assert stats["entries"] == 1 and stats["scoped_entries"] == 0
    with sqlite3.connect(p) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(qa_cache)").fetchall()}
        assert {"related_files", "file_hashes"} <= cols

    def boom(_conn: sqlite3.Connection) -> None:
        raise RuntimeError("v3 migration boom")

    with sqlite3.connect(p) as conn:
        conn.execute("PRAGMA user_version = 2")
    monkeypatch.setattr(semmod, "_INITIALIZED_CACHE_DBS", set())
    monkeypatch.setattr(semmod, "_migrate_cache_schema", boom)
    with pytest.raises(RuntimeError, match="v3 migration boom"):
        with semmod._connect_cache(tmp_path):
            pass
    with sqlite3.connect(p) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 2


def test_file_scoped_qa_durability_soft_stale_pruning_and_cli(git_repo: Path) -> None:
    save_local_runtime(embed_backend="disabled")
    init_context(git_repo)
    (git_repo / "src").mkdir()
    (git_repo / "src" / "core.py").write_text("def core() -> int:\n    return 1\n", encoding="utf-8")
    (git_repo / "src" / "other.py").write_text("def other() -> int:\n    return 2\n", encoding="utf-8")
    run_git(git_repo, "add", ".")
    run_git(git_repo, "commit", "-m", "add core and other")

    # Store via CLI --file with path traversal attempt stripped safely; also verify <dir> and missing file handling
    res_store = CliRunner().invoke(
        app,
        [
            "cache",
            "store",
            "What does core return?",
            "core() returns [1]",
            "--path",
            str(git_repo),
            "--file",
            "src/core.py",
            "--file",
            "../outside.py",
        ],
    )
    assert res_store.exit_code == 0, res_store.output
    store_qa(git_repo, "What is in src dir?", "core and other", related_files=["src"])
    store_qa(git_repo, "Unscoped question?", "Old answer")

    # Unrelated commit advances HEAD -> scoped src/core.py entry stays FRESH, unscoped becomes soft-stale!
    (git_repo / "src" / "other.py").write_text("def other() -> int:\n    return 3\n", encoding="utf-8")
    run_git(git_repo, "add", "src/other.py")
    run_git(git_repo, "commit", "-m", "touch other only")

    fresh = lookup_qa(git_repo, "What does core return?", include_stale=False)
    assert fresh is not None and fresh.stale is False and fresh.related_files == ["src/core.py"]

    dir_stale = lookup_qa(git_repo, "What is in src dir?")
    assert dir_stale is not None and dir_stale.stale is True and dir_stale.changed_files == ["src"]

    # Fresh entry takes precedence over stale entry for same normalized question
    store_qa(git_repo, "Unscoped question?", "New answer")
    latest = lookup_qa(git_repo, "Unscoped question?")
    assert latest is not None and latest.answer == "New answer" and latest.stale is False

    # Backdate a fresh file-scoped entry >20 days and verify store_qa pruning preserves it while deleting stale >14d
    with semmod._connect_cache(git_repo) as conn:
        old_ts = (datetime.now(UTC) - timedelta(days=20)).isoformat()
        conn.execute("UPDATE qa_cache SET ts = ? WHERE question = ?", (old_ts, "What does core return?"))
        conn.execute("UPDATE qa_cache SET ts = ? WHERE answer = ?", (old_ts, "Old answer"))
    store_qa(git_repo, "Trigger prune?", "ok")
    assert lookup_qa(git_repo, "What does core return?", include_stale=False) is not None
    assert lookup_qa(git_repo, "Unscoped question?", include_stale=False) is not None
    with semmod._connect_cache(git_repo) as conn:
        assert conn.execute("SELECT COUNT(*) FROM qa_cache WHERE answer = 'Old answer'").fetchone()[0] == 0

    # Uncommitted edit to src/core.py makes its scoped entry soft-stale immediately
    (git_repo / "src" / "core.py").write_text("def core() -> int:\n    return 99\n", encoding="utf-8")
    cli_hit = CliRunner().invoke(app, ["cache", "lookup", "What does core return?", "--path", str(git_repo)])
    assert cli_hit.exit_code == 0, cli_hit.output
    assert "STALE:" in cli_hit.output and "src/core.py" in cli_hit.output and "core() returns [1]" in cli_hit.output

    cli_fresh_only = CliRunner().invoke(
        app, ["cache", "lookup", "What does core return?", "--path", str(git_repo), "--fresh-only"]
    )
    assert cli_fresh_only.exit_code == 1

    # clear_cache(stale_only=True) deletes only stale entries and preserves fresh ones
    removed = clear_cache(git_repo, stale_only=True)
    assert removed >= 2
    assert cache_stats(git_repo)["stale_entries"] == 0
