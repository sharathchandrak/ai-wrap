from __future__ import annotations

import json
from pathlib import Path

import httpx

from aiorch.cache.semantic import cache_db_path, store_qa
from aiorch.compress.ollama_client import OllamaClient
from aiorch.state.schema import WorkingSetEntry
from aiorch.state.store import init_context, load_state, save_state
from aiorch.state.warm_context import (
    compute_dirty_state,
    format_warm_block,
    refresh_warm_context,
    warm_context_path,
    warm_context_summary,
)
from tests.conftest import run_git


def test_warm_context_captures_dirty_skeleton_symbols_cache_and_dirty_hash_invalidation(
    git_repo: Path,
) -> None:
    init_context(git_repo)
    (git_repo / "app.py").write_text("def handle_req(x: int) -> int:\n    return x + 2\n", encoding="utf-8")
    (git_repo / "brand_new.py").write_text("def brand_new_helper() -> str:\n    return 'ok'\n", encoding="utf-8")

    # Seed semantic cache for current HEAD without touching Ollama network
    client = OllamaClient(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"embeddings": [[1.0, 0.0, 0.0]]}))
    )
    store_qa(git_repo, "How does app.py handle requests?", "Returns x + 2.", client=client)
    client.close()

    state = load_state(git_repo)
    state.active_working_set = [WorkingSetEntry(path="app.py", purpose="entry")]
    save_state(git_repo, state, trigger="update")

    wpath = warm_context_path(git_repo)
    assert wpath.is_file()
    data = json.loads(wpath.read_text(encoding="utf-8"))
    assert data["schema_version"] == 1
    assert data["head_sha"] == state.head_sha
    assert len(data["dirty_hash"]) >= 16
    assert "app.py" in data["diff_skeleton"] and "brand_new.py" in data["diff_skeleton"]
    assert "def handle_req" in data["hot_symbols"] and "[L1-2]" in data["hot_symbols"]
    assert "def brand_new_helper" in data["hot_symbols"]
    assert any("How does app.py handle requests?" in q["question"] for q in data["cached_qa_topics"])

    rendered = format_warm_block(data, max_chars=2800)
    assert len(rendered) <= 2800
    assert "Hot symbols" in rendered and "Warm Q&A cache" in rendered

    # Subsequent edit to an ALREADY dirty file changes dirty_hash even though git status paths stay identical
    old_hash = data["dirty_hash"]
    (git_repo / "app.py").write_text("def handle_req(x: int) -> int:\n    return x + 999\n", encoding="utf-8")
    _sha, new_hash, _stats = compute_dirty_state(git_repo)
    assert new_hash != old_hash

    stale_rendered = format_warm_block(data, stale=True, max_chars=2800)
    assert "stale warm snapshot" in stale_rendered.lower()


def test_warm_context_handles_deleted_dirty_files_and_skips_uninitialized(tmp_path: Path) -> None:
    assert refresh_warm_context(tmp_path) is None
    assert not warm_context_path(tmp_path).exists()


def test_warm_context_skips_vanished_staged_and_deleted_tracked_files(git_repo: Path) -> None:
    (git_repo / "vanish.py").write_text("def gone() -> int:\n    return 1\n", encoding="utf-8")
    run_git(git_repo, "add", "vanish.py")
    run_git(git_repo, "commit", "-m", "add vanish.py")

    init_context(git_repo)
    # Modify and stage, then delete on disk (status like "MD" or "AD" / deleted in worktree)
    (git_repo / "vanish.py").write_text("def gone() -> int:\n    return 2\n", encoding="utf-8")
    run_git(git_repo, "add", "vanish.py")
    (git_repo / "vanish.py").unlink()

    head_sha, dirty_hash, stats = compute_dirty_state(git_repo)
    assert head_sha
    assert dirty_hash
    assert all(s["path"] != "vanish.py" for s in stats)

    out = refresh_warm_context(git_repo, force=True)
    assert out == warm_context_path(git_repo)
    data = json.loads(out.read_text(encoding="utf-8"))
    assert all(s["path"] != "vanish.py" for s in data["dirty_files"])
    assert not cache_db_path(git_repo).exists()


def test_warm_context_skips_rebuild_when_unchanged_and_truncates_cleanly(git_repo: Path) -> None:
    init_context(git_repo)
    (git_repo / "brand_new.py").write_text("def brand_new_helper() -> str:\n    return 'ok'\n", encoding="utf-8")

    first = refresh_warm_context(git_repo)
    assert first is not None and first.is_file()
    gen_first = json.loads(first.read_text(encoding="utf-8"))["generated_at"]

    # Second call without force and no changes should skip rebuild and keep generated_at identical
    second = refresh_warm_context(git_repo)
    assert second == first
    gen_second = json.loads(first.read_text(encoding="utf-8"))["generated_at"]
    assert gen_second == gen_first

    # Format truncation & empty behavior
    assert format_warm_block({}) == ""
    long_payload = {
        "hot_symbols": "\n".join(f"mod_{i}.py:\n  def fn_{i}() [L1-2]" for i in range(40)),
        "diff_skeleton": "Changed files (1): +10/-0",
        "cached_qa_topics": [{"id": 1, "question": "What does fn_0 do?"}],
    }
    clipped = format_warm_block(long_payload, max_chars=240)
    assert len(clipped) <= 240
    assert clipped.endswith("... (warm truncated)")


def test_save_state_refreshes_warm_hot_symbols_when_working_set_changes_on_clean_tree(git_repo: Path) -> None:
    (git_repo / "pinned_mod.py").write_text("def pinned_fn() -> str:\n    return 'pinned'\n", encoding="utf-8")
    run_git(git_repo, "add", "pinned_mod.py")
    run_git(git_repo, "commit", "-m", "add pinned_mod.py")

    (git_repo / "committed_mod.py").write_text("def committed_fn() -> str:\n    return 'ok'\n", encoding="utf-8")
    run_git(git_repo, "add", "committed_mod.py")
    run_git(git_repo, "commit", "-m", "add committed_mod.py")

    init_context(git_repo)
    run_git(git_repo, "add", ".ai-context")
    run_git(git_repo, "commit", "-m", "commit ai-context")

    state = load_state(git_repo)
    save_state(git_repo, state, trigger="update")
    initial_warm = json.loads(warm_context_path(git_repo).read_text(encoding="utf-8"))
    assert "committed_mod.py:" in initial_warm["hot_symbols"]
    assert "def committed_fn() -> str [L1-2]" in initial_warm["hot_symbols"]

    # Explicit active_working_set overrides clean-HEAD fallback to prioritize pinned_mod.py
    state.active_working_set = [WorkingSetEntry(path="pinned_mod.py", purpose="focus")]
    save_state(git_repo, state, trigger="update")
    updated_warm = json.loads(warm_context_path(git_repo).read_text(encoding="utf-8"))
    assert "pinned_mod.py:" in updated_warm["hot_symbols"]
    assert "def pinned_fn() -> str [L1-2]" in updated_warm["hot_symbols"]


def test_warm_context_clean_head_prefers_prod_over_tests_and_keeps_durable_qa_topics(git_repo: Path) -> None:
    from aiorch.config import save_local_runtime

    save_local_runtime(embed_backend="disabled")
    init_context(git_repo)
    (git_repo / "src").mkdir()
    (git_repo / "tests").mkdir()
    (git_repo / "src" / "prod.py").write_text("def prod_entry() -> int:\n    return 1\n", encoding="utf-8")
    (git_repo / "tests" / "test_prod.py").write_text(
        "def test_prod_entry() -> None:\n    assert True\n", encoding="utf-8"
    )
    run_git(git_repo, "add", ".")
    run_git(git_repo, "commit", "-m", "add prod and test")

    # Store a file-scoped Q&A on src/prod.py, then make an unrelated commit updating tests/test_prod.py last
    store_qa(git_repo, "What does prod_entry return?", "1", related_files=["src/prod.py"])
    (git_repo / "tests" / "test_prod.py").write_text(
        "def test_prod_entry() -> None:\n    assert 1 == 1\n", encoding="utf-8"
    )
    run_git(git_repo, "add", "tests/test_prod.py")
    run_git(git_repo, "commit", "-m", "update test only")

    wpath = refresh_warm_context(git_repo, force=True)
    assert wpath is not None
    data = json.loads(wpath.read_text(encoding="utf-8"))
    assert data["hot_symbols"].index("src/prod.py:") < data["hot_symbols"].index("tests/test_prod.py:")
    assert any(t["question"] == "What does prod_entry return?" for t in data["cached_qa_topics"])
    assert format_warm_block({}, stale=True) == ""


def test_refresh_warm_context_recomputes_dirty_state_inside_lock(git_repo: Path, monkeypatch) -> None:
    import contextlib

    import aiorch.state.warm_context as wc

    init_context(git_repo)
    target = git_repo / "app.py"
    target.write_text("def v1() -> int:\n    return 1\n", encoding="utf-8")

    real_file_lock = wc.file_lock
    mutated = {"done": False}

    @contextlib.contextmanager
    def mutating_lock(lock_path: Path):
        with real_file_lock(lock_path):
            if not mutated["done"]:
                mutated["done"] = True
                target.write_text("def v2_after_lock() -> int:\n    return 2\n", encoding="utf-8")
            yield

    monkeypatch.setattr(wc, "file_lock", mutating_lock)
    out = refresh_warm_context(git_repo)
    assert out is not None
    data = json.loads(out.read_text(encoding="utf-8"))
    _sha, expected_hash, expected_stats = compute_dirty_state(git_repo)
    assert data["dirty_hash"] == expected_hash
    assert data["dirty_files"] == expected_stats
    assert "def v2_after_lock() -> int [L1-2]" in data["hot_symbols"]


def test_collect_dirty_stats_skips_nul_byte_path_without_crashing(git_repo: Path) -> None:
    from aiorch.state.schema import FileChange
    from aiorch.state.warm_context import _collect_dirty_stats

    assert _collect_dirty_stats(git_repo, [FileChange(status="??", path="bad\x00.py")]) == []


def test_warm_context_summary_reports_missing_corrupt_fresh_and_drifted_states(git_repo: Path) -> None:
    from aiorch.config import save_local_runtime

    missing = warm_context_summary(git_repo)
    assert missing["exists"] is False and missing["stale"] is None and missing["hot_symbols_count"] == 0

    init_context(git_repo)
    wpath = warm_context_path(git_repo)
    wpath.parent.mkdir(parents=True, exist_ok=True)
    wpath.write_text("{corrupt", encoding="utf-8")
    assert warm_context_summary(git_repo)["exists"] is False

    save_local_runtime(embed_backend="disabled")
    (git_repo / "app.py").write_text("def alpha() -> int:\n    return 1\n", encoding="utf-8")
    store_qa(git_repo, "What is alpha?", "Returns 1.", related_files=["app.py"])
    refresh_warm_context(git_repo, force=True)

    fresh = warm_context_summary(git_repo)
    assert fresh["exists"] is True
    assert fresh["stale"] is False
    assert fresh["head_match"] is True
    assert fresh["hot_symbols_count"] >= 1
    assert fresh["hot_symbols_chars"] > 0
    assert fresh["cached_qa_topics_count"] == 1
    assert fresh["dirty_files_count"] >= 1

    # Dirty file drift sets stale=True while head_match remains True
    (git_repo / "app.py").write_text("def alpha() -> int:\n    return 2\n", encoding="utf-8")
    dirty_drift = warm_context_summary(git_repo)
    assert dirty_drift["exists"] is True
    assert dirty_drift["head_match"] is True
    assert dirty_drift["stale"] is True

    # Advancing HEAD without refreshing warm_context sets head_match=False and stale=True
    run_git(git_repo, "add", "app.py")
    run_git(git_repo, "commit", "-m", "advance head")
    head_drift = warm_context_summary(git_repo)
    assert head_drift["exists"] is True
    assert head_drift["head_match"] is False
    assert head_drift["stale"] is True


def test_warm_context_d9_context_only_commit_stays_fresh_without_stop(git_repo: Path) -> None:
    from aiorch.hooks import handle_session_start
    from aiorch.state.brief import build_handoff_prompt

    (git_repo / "app.py").write_text("def greet() -> str:\n    return 'hi'\n", encoding="utf-8")
    run_git(git_repo, "add", "app.py")
    run_git(git_repo, "commit", "-m", "add app.py")

    init_context(git_repo)
    run_git(git_repo, "add", ".ai-context", ".gitignore")
    run_git(git_repo, "commit", "-m", "init ai-context")

    # Save handoff (refreshes warm_context.json at pre-commit SHA), then commit ONLY .ai-context/ without calling stop
    state = load_state(git_repo)
    state.current_objective = "D9 context-only check"
    save_state(git_repo, state, trigger="update")
    run_git(git_repo, "add", ".ai-context")
    run_git(git_repo, "commit", "-m", "chore: refresh handoff checkpoint")

    summary = warm_context_summary(git_repo)
    assert summary["exists"] is True
    assert summary["head_match"] is True
    assert summary["stale"] is False

    hook_out = handle_session_start({"cwd": str(git_repo)}, fmt="antigravity")
    msg = hook_out["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "stale warm snapshot" not in msg.lower()
    assert "def greet() -> str [L1-2]" in msg

    brief = build_handoff_prompt(git_repo, include_warm=True)
    assert "stale warm snapshot" not in brief.lower()

    # Subsequent non-.ai-context/ code commit MUST mark warm_context stale
    (git_repo / "app.py").write_text("def greet() -> str:\n    return 'bye'\n", encoding="utf-8")
    run_git(git_repo, "add", "app.py")
    run_git(git_repo, "commit", "-m", "feat: update greet")

    drifted = warm_context_summary(git_repo)
    assert drifted["head_match"] is False
    assert drifted["stale"] is True
    stale_msg = handle_session_start({"cwd": str(git_repo)}, fmt="antigravity")["injectSteps"][0]["systemMessage"][
        "systemMessage"
    ]
    assert "stale warm snapshot" in stale_msg.lower()


def test_clean_tree_watched_files_detect_post_stop_edit_without_git(git_repo: Path) -> None:
    from aiorch.hooks import handle_session_start, handle_stop

    (git_repo / "app.py").write_text("def greet() -> str:\n    return 'hi'\n", encoding="utf-8")
    run_git(git_repo, "add", "app.py")
    run_git(git_repo, "commit", "-m", "add app")
    init_context(git_repo)
    run_git(git_repo, "add", ".ai-context", ".gitignore")
    run_git(git_repo, "commit", "-m", "init ai-context")

    assert handle_stop({"cwd": str(git_repo)}, fmt="antigravity") == {}
    data = json.loads(warm_context_path(git_repo).read_text(encoding="utf-8"))
    assert data["dirty_files"] == []
    assert "app.py" in [entry["path"] for entry in data["watched_files"]]

    assert warm_context_summary(git_repo)["stale"] is False
    fresh_msg = handle_session_start({"cwd": str(git_repo)}, fmt="antigravity")["injectSteps"][0]["systemMessage"][
        "systemMessage"
    ]
    assert "stale warm snapshot" not in fresh_msg.lower()

    # Modifying a tracked clean file after stop immediately trips zero-subprocess staleness.
    (git_repo / "app.py").write_text("def greet() -> str:\n    return 'modified'\n", encoding="utf-8")
    assert warm_context_summary(git_repo)["stale"] is True
    stale_msg = handle_session_start({"cwd": str(git_repo)}, fmt="antigravity")["injectSteps"][0]["systemMessage"][
        "systemMessage"
    ]
    assert "stale warm snapshot" in stale_msg.lower()

    # Legacy warm_context.json without watched_files remains backward-compatible.
    data.pop("watched_files")
    warm_context_path(git_repo).write_text(json.dumps(data, indent=2), encoding="utf-8")
    assert warm_context_summary(git_repo)["stale"] is False
    compat_msg = handle_session_start({"cwd": str(git_repo)}, fmt="antigravity")["injectSteps"][0]["systemMessage"][
        "systemMessage"
    ]
    assert "stale warm snapshot" not in compat_msg.lower()
