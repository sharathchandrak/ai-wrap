from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from aiorch.cache.semantic import cache_stats, clear_cache, lookup_qa, store_qa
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
