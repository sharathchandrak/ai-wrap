from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from aiorch.cache.semantic import (
    DEFAULT_CACHE_THRESHOLD,
    cache_stats,
    clear_cache,
    lookup_qa,
    store_qa,
)
from aiorch.cli import app
from aiorch.compress.ollama_client import ModelNotFoundError, OllamaClient
from aiorch.state.store import init_context
from aiorch.status import roi_metrics
from aiorch.telemetry.db import daily_savings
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

    # Commit invalidates old HEAD SHA entries automatically
    (git_repo / "app.py").write_text("print('v2')\n", encoding="utf-8")
    run_git(git_repo, "add", "app.py")
    run_git(git_repo, "commit", "-m", "chore: advance head")
    assert lookup_qa(git_repo, "Explain auth flow", threshold=0.9, client=client) is None

    stats = cache_stats(git_repo)
    assert stats["entries"] == 1 and stats["total_hits"] == 1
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
