"""Cycle 3 tests for linked git worktree shared telemetry & Q&A cache vs per-worktree state."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from aiorch.cache.semantic import cache_db_path, lookup_qa, store_qa
from aiorch.compress.captures import write_capture
from aiorch.compress.filtering import shared_context_root
from aiorch.compress.shell_runner import run_shell_cli
from aiorch.config import save_local_runtime
from aiorch.hooks import handle_session_start
from aiorch.state.store import init_context
from aiorch.state.tier0 import run_check
from aiorch.state.warm_context import _read_cached_qa_topics, refresh_warm_context, warm_context_path
from aiorch.status import status_report
from aiorch.telemetry.db import db_path
from tests.conftest import run_git


def test_shared_context_root_resolves_linked_worktree_and_bails_out_safely(git_repo: Path, tmp_path: Path) -> None:
    init_context(git_repo, name="demo")
    run_git(git_repo, "add", ".ai-context")
    run_git(git_repo, "commit", "-m", "track context")

    # Main repo itself returns unchanged.
    assert shared_context_root(git_repo) == git_repo

    # Real linked worktree created by git points back to main_root.
    wt_dir = tmp_path / "wt-real"
    run_git(git_repo, "worktree", "add", "-b", "feat/wt", str(wt_dir), "HEAD")
    try:
        assert shared_context_root(wt_dir) == git_repo.resolve()
        assert db_path(wt_dir) == db_path(git_repo.resolve())
        assert cache_db_path(wt_dir) == cache_db_path(git_repo.resolve())
    finally:
        run_git(git_repo, "worktree", "remove", "--force", str(wt_dir))

    # Synthetic worktree with a relative `gitdir:` pointer resolves cleanly too.
    rel_wt = git_repo / "sub-wt"
    rel_wt.mkdir()
    fake_wt_git = git_repo / ".git" / "worktrees" / "relwt"
    fake_wt_git.mkdir(parents=True)
    (fake_wt_git / "commondir").write_text("../..\n", encoding="utf-8")
    (rel_wt / ".git").write_text("gitdir: ../.git/worktrees/relwt\n", encoding="utf-8")
    assert shared_context_root(rel_wt) == git_repo.resolve()

    # Submodule-like `.git` file (no `commondir`) stays scoped to its own root.
    submod = tmp_path / "submod"
    submod.mkdir()
    (git_repo / ".git" / "modules" / "sub").mkdir(parents=True)
    (submod / ".git").write_text(f"gitdir: {git_repo / '.git' / 'modules' / 'sub'}\n", encoding="utf-8")
    assert shared_context_root(submod) == submod

    # Bare-repo worktree (`commondir` ends in `repo.git`, not `.git`) stays isolated.
    bare_dir = tmp_path / "bare.git"
    (bare_dir / "worktrees" / "bw").mkdir(parents=True)
    (bare_dir / "worktrees" / "bw" / "commondir").write_text("../..\n", encoding="utf-8")
    (tmp_path / ".ai-context").mkdir(exist_ok=True)
    bare_wt = tmp_path / "bare-wt"
    bare_wt.mkdir()
    (bare_wt / ".git").write_text(f"gitdir: {bare_dir / 'worktrees' / 'bw'}\n", encoding="utf-8")
    assert shared_context_root(bare_wt) == bare_wt

    # Linked worktree whose main repo has NO `.ai-context/` returns worktree root unchanged.
    uninit_main = tmp_path / "uninit-main"
    uninit_main.mkdir()
    run_git(uninit_main, "init", "-b", "main")
    run_git(uninit_main, "config", "user.email", "test@example.com")
    run_git(uninit_main, "config", "user.name", "Test User")
    (uninit_main / "a.txt").write_text("hi\n", encoding="utf-8")
    run_git(uninit_main, "add", ".")
    run_git(uninit_main, "commit", "-m", "init")
    uninit_wt = tmp_path / "uninit-wt"
    run_git(uninit_main, "worktree", "add", "-b", "wt2", str(uninit_wt), "HEAD")
    try:
        assert shared_context_root(uninit_wt) == uninit_wt
    finally:
        run_git(uninit_main, "worktree", "remove", "--force", str(uninit_wt))

    # Non-git directory and corrupt NUL-byte `.git` file fail open safely.
    plain = tmp_path / "plain"
    plain.mkdir()
    assert shared_context_root(plain) == plain
    (plain / ".git").write_bytes(b"gitdir: \x00broken\n")
    assert shared_context_root(plain) == plain


def test_worktree_telemetry_and_cache_survive_worktree_removal(
    git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_local_runtime(embed_backend="disabled")
    init_context(git_repo, name="demo")
    # Configure a real noisy passing Tier 0 check runnable without extra fixtures.
    (git_repo / "shared_mod.py").write_text("def shared_fn() -> int:\n    return 7\n", encoding="utf-8")
    cfg_path = git_repo / ".ai-context" / "config.toml"
    cfg_text = cfg_path.read_text(encoding="utf-8")
    script_arg = "print('\\n'.join(f'test_{i} PASSED' for i in range(90)))"
    cfg_path.write_text(
        cfg_text + f"\n[checks]\nnoisy = {json.dumps([sys.executable, '-c', script_arg])}\n",
        encoding="utf-8",
    )
    run_git(git_repo, "add", ".ai-context", "shared_mod.py")
    run_git(git_repo, "commit", "-m", "track context")

    wt_dir = tmp_path / "wt-dogfood"
    run_git(git_repo, "worktree", "add", "-b", "feat/cycle3-test", str(wt_dir), "HEAD")
    head_sha = run_git(git_repo, "rev-parse", "HEAD").strip()
    main_warm_before = warm_context_path(git_repo).read_text(encoding="utf-8")
    (wt_dir / "wt_only.py").write_text("def wt_helper() -> int:\n    return 42\n", encoding="utf-8")

    # Run Tier 0 check, ai-wrap run shell offload, and Q&A cache write inside the worktree.
    monkeypatch.setenv("PYTHONIOENCODING", "utf-8")
    res = run_check(wt_dir, "noisy")
    assert res.ok and res.capture_path is not None
    # Capture remains per-worktree under `<wt_dir>/.ai-context/local/logs/captures/...`.
    assert (wt_dir / res.capture_path).is_file()

    shell_code = (
        "for i in range(600):\n    print(f'PASSED test_item_{i}')\nprint('AssertionError: boom')\nraise SystemExit(1)\n"
    )
    rc = run_shell_cli(["--", sys.executable, "-c", shell_code], cwd=wt_dir)
    assert rc == 1

    stored_id = store_qa(
        wt_dir,
        "Where does shared telemetry live?",
        "In the main repo .ai-context/local/telemetry.db resolved via shared_context_root().",
    )
    assert stored_id > 0
    (wt_dir / "wt_commit.py").write_text("x = 1\n", encoding="utf-8")
    run_git(wt_dir, "add", "wt_commit.py")
    run_git(wt_dir, "commit", "-m", "advance worktree head")
    durable_id = store_qa(
        wt_dir,
        "What does shared_fn return?",
        "7",
        related_files=["shared_mod.py"],
    )
    assert durable_id > 0

    # Shared telemetry/cache exist under main repo; warm_context & captures remain isolated per worktree.
    assert (git_repo / ".ai-context" / "local" / "telemetry.db").is_file()
    assert (git_repo / ".ai-context" / "local" / "semantic_cache.db").is_file()
    assert not (wt_dir / ".ai-context" / "local" / "telemetry.db").exists()
    assert not (wt_dir / ".ai-context" / "local" / "semantic_cache.db").exists()
    assert warm_context_path(wt_dir).is_file()
    assert "wt_helper" in warm_context_path(wt_dir).read_text(encoding="utf-8")
    assert warm_context_path(git_repo).read_text(encoding="utf-8") == main_warm_before

    # Worktree warm_context + SessionStart see shared Q&A topics & shared last_verification.
    assert refresh_warm_context(wt_dir, force=True) is not None
    topics = _read_cached_qa_topics(wt_dir, head_sha)
    assert any("Where does shared telemetry live?" in str(t["question"]) for t in topics)

    ss = handle_session_start({"cwd": str(wt_dir)}, fmt="antigravity")
    ss_msg = ss["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "Last Tier 0 check: noisy PASS" in ss_msg

    # Extra capture check via captures API directly stays worktree-scoped.
    rel_cap, _ = write_capture(wt_dir, kind="diff", scrubbed_text="diff --git a/x b/x\n")
    assert rel_cap is not None and (wt_dir / rel_cap).is_file()

    # Remove the linked worktree (simulating post-merge cleanup).
    run_git(git_repo, "worktree", "remove", "--force", str(wt_dir))

    # Main repo still retains all worktree telemetry, daily savings, and cached Q&A!
    rep = status_report(git_repo)
    assert rep["offload"]["repo"]["tier0_runs"] >= 1
    assert rep["offload"]["repo"]["compression_runs"] >= 2
    assert rep["offload"]["repo"]["tokens_kept_out_of_cloud"] > 0
    assert len(rep["daily_savings"]) >= 1
    assert any(r["kind"] == "shell" for r in rep["recent"]["compressions"])

    hit = lookup_qa(git_repo, "Where does shared telemetry live?")
    assert hit is not None and hit.match_type == "exact" and hit.stale is False
    assert "shared_context_root()" in hit.answer
    durable_hit = lookup_qa(git_repo, "What does shared_fn return?", include_stale=False)
    assert durable_hit is not None and durable_hit.stale is False and durable_hit.answer == "7"
    assert durable_hit.head_sha != head_sha
    assert os.fspath(db_path(git_repo)) == str(git_repo / ".ai-context" / "local" / "telemetry.db")
    assert json.loads(json.dumps(rep["offload"]))["repo"]["tier0_runs"] >= 1
