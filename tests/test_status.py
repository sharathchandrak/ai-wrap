from __future__ import annotations

import json
import socket
from pathlib import Path

import pytest

from aiorch.config import GlobalConfig, LocalRuntimeConfig, ProviderConfig
from aiorch.state.store import LOCAL_DIR, context_dir, init_context
from aiorch.status import status_report
from aiorch.telemetry.db import (
    RunMetrics,
    db_path,
    record_cache_hit,
    record_request,
    record_run,
    record_tier0_run,
    set_cooldown,
)


def test_status_report_zero_network_and_uninitialized_repo_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_network(*_args, **_kwargs):
        raise AssertionError("status_report() must never perform network calls")

    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(socket.socket, "connect", no_network)

    rep = status_report(tmp_path)
    assert not context_dir(tmp_path).exists()
    assert not db_path(tmp_path).exists()
    assert rep["offload"]["repo"]["tokens_kept_out_of_cloud"] == 0
    assert rep["offload"]["repo"]["proxy_offload_ratio"] is None
    assert rep["offload"]["global"]["cloud_tracked"] is False
    assert rep["proxy"]["has_cloud_providers"] is False
    assert rep["handoff"] is None


def test_status_report_single_pass_offload_roi_parity_and_models(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    init_context(tmp_path)
    monkeypatch.setenv("OLLAMA_HOST", "0.0.0.0:11435")

    # Repo-pinned profile + hook receipt
    (context_dir(tmp_path) / "config.toml").write_text('stack = "python"\nprofile = "12gb"\n', encoding="utf-8")
    hook_path = context_dir(tmp_path) / LOCAL_DIR / "last_hook.json"
    hook_path.parent.mkdir(parents=True, exist_ok=True)
    hook_path.write_text(
        json.dumps({"session_start": {"ts": "2026-12-10T10:00:00Z", "format": "claude", "injected_chars": 1200}}),
        encoding="utf-8",
    )

    cfg = GlobalConfig(
        providers={
            "claude": ProviderConfig(adapter="anthropic", model="claude-sonnet-4-5", hourly_request_cap=10),
            "remote_ollama": ProviderConfig(adapter="ollama", base_url="http://10.0.0.5:11434/v1"),
        }
    )

    # Seed mixed v3 + legacy v2 compressions, tier0, cache hit, local + cloud proxy requests
    record_run(
        tmp_path,
        RunMetrics(
            kind="diff",
            model="qwen2.5-coder:latest",
            prompt_tokens=300,
            eval_tokens=100,
            raw_est_tokens=1500,
            emitted_est_tokens=500,
            net_tokens_saved=1000,
            mode="hybrid",
            fidelity_status="passed",
        ),
    )
    record_run(tmp_path, RunMetrics(kind="log", model="old", prompt_tokens=120, eval_tokens=80))  # legacy v2
    record_tier0_run(tmp_path)
    record_cache_hit(tmp_path, 400)
    record_request(
        tmp_path,
        provider="remote_ollama",
        status=200,
        prompt_tokens=500,
        completion_tokens=100,
        is_local=True,
    )
    record_request(
        tmp_path,
        provider="claude",
        status=200,
        prompt_tokens=300,
        completion_tokens=100,
        est_cost_usd=0.005,
    )

    rep = status_report(tmp_path, cfg)
    repo_off = rep["offload"]["repo"]
    glob_off = rep["offload"]["global"]
    roi = rep["roi"]

    assert repo_off["compression_runs"] == 2
    assert repo_off["compression_net_tokens_saved"] == 1000
    assert repo_off["compression_local_compute_tokens"] == 600
    assert repo_off["tier0_runs"] == 1
    assert repo_off["cache_hits"] == 1
    assert repo_off["cache_tokens_saved"] == 400
    assert repo_off["local_proxy_tokens"] == 600
    assert repo_off["cloud_proxy_tokens"] == 400
    assert repo_off["tokens_kept_out_of_cloud"] == 2000  # 1000 + 400 + 600
    assert repo_off["proxy_offload_ratio"] == 0.6

    assert glob_off["cloud_tracked"] is True
    assert glob_off["cloud_24h_tokens"] == 400
    assert glob_off["cloud_sources"] == ["proxy"]

    assert roi["local_tokens"] == 600
    assert roi["cloud_tokens"] == 400
    assert roi["offload_ratio"] == 0.6
    assert roi["compression_tokens"] == 1200  # 1000 v3 + 200 legacy v2
    assert roi["est_cost_saved_usd"] == round((2000 + 200) / 1_000_000 * 3.0, 4)

    assert rep["models"]["active_profile"] == "12gb"
    assert rep["models"]["profile_source"] == "repo"
    assert rep["models"]["coder"] == "qwen2.5-coder:latest"
    assert rep["models"]["ollama_base_url"] == "http://localhost:11435"
    assert rep["models"]["cache_partition"] == {"model": "nomic-embed-text:latest", "prefix_scheme": "nomic"}
    assert "embed_num_gpu" not in rep["models"]
    assert rep["providers"]["local"]["model"] == "qwen2.5-coder:latest"
    assert rep["providers"]["remote_ollama"]["usage_ratio"] == 0.0
    assert rep["providers"]["remote_ollama"]["window"] == {"requests": 0, "tokens": 0}
    assert rep["handoff"]["hook_receipt"]["session_start"]["format"] == "claude"
    assert rep["proxy"]["has_cloud_providers"] is True
    assert rep["recent"]["compressions"][0]["fidelity_status"] == "not_applicable"
    assert rep["recent"]["compressions"][1]["net_tokens_saved"] == 1000


def test_status_report_fail_open_on_corrupt_repo_config_and_hook_receipt(tmp_path: Path) -> None:
    init_context(tmp_path)
    (context_dir(tmp_path) / "config.toml").write_text("bad = [toml", encoding="utf-8")
    hook_path = context_dir(tmp_path) / LOCAL_DIR / "last_hook.json"
    hook_path.parent.mkdir(parents=True, exist_ok=True)
    hook_path.write_text("{corrupt json", encoding="utf-8")

    rep = status_report(tmp_path)
    assert rep["models"]["active_profile"] == "6gb"
    assert rep["models"]["profile_source"] == "global"
    assert rep["handoff"]["hook_receipt"] is None

    rep_override = status_report(tmp_path, profile_override="24gb")
    assert rep_override["models"]["active_profile"] == "24gb"


def test_status_report_local_runtime_modes_capabilities_and_none_providers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_network(*_args, **_kwargs):
        raise AssertionError("status_report() must never perform network calls")

    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(socket.socket, "connect", no_network)

    # 1. backend="none" omits "local" from providers while preserving recorded cooldowns
    set_cooldown(tmp_path, "antigravity", 300, "manual_switch")
    cfg_none = GlobalConfig(local_runtime=LocalRuntimeConfig(backend="none", embed_backend="disabled"))
    rep_none = status_report(tmp_path, cfg_none)
    assert "local" not in rep_none["providers"]
    assert "antigravity" in rep_none["providers"]
    assert rep_none["models"]["backend"] == "none"
    assert rep_none["models"]["base_url"] == ""
    assert rep_none["models"]["embed_backend"] == "disabled"
    assert rep_none["models"]["embed_base_url"] == ""
    assert rep_none["models"]["cache_partition"] == {"model": "exact_only", "prefix_scheme": "exact_only"}
    assert rep_none["models"]["capabilities"]["can_embed"] is False

    # 2. openai_compat + split ollama embed preserves bare model ID when embed uses ollama, or vice versa
    cfg_oai = GlobalConfig(
        local_runtime=LocalRuntimeConfig(
            backend="openai_compat",
            base_url="http://127.0.0.1:8080",
            embed_backend="same",
        )
    )
    rep_oai = status_report(tmp_path, cfg_oai)
    assert "local" in rep_oai["providers"]
    assert rep_oai["models"]["backend"] == "openai_compat"
    assert rep_oai["models"]["base_url"] == "http://127.0.0.1:8080"
    assert rep_oai["models"]["embed_backend"] == "openai_compat"
    assert rep_oai["models"]["cache_partition"] == {"model": "nomic-embed-text", "prefix_scheme": "nomic"}
    assert rep_oai["models"]["capabilities"]["can_pull"] is False

    # 3. backend="none" + split ollama embed keeps cache partition + embed URL
    cfg_split = GlobalConfig(
        local_runtime=LocalRuntimeConfig(
            backend="none",
            embed_backend="ollama",
            embed_base_url="http://127.0.0.1:11435",
        )
    )
    rep_split = status_report(tmp_path, cfg_split)
    assert "local" not in rep_split["providers"]
    assert rep_split["models"]["embed_backend"] == "ollama"
    assert rep_split["models"]["embed_base_url"] == "http://127.0.0.1:11435"
    assert rep_split["models"]["cache_partition"] == {"model": "nomic-embed-text:latest", "prefix_scheme": "nomic"}
    assert rep_split["models"]["capabilities"]["can_embed"] is True
    assert rep_split["models"]["capabilities"]["can_switch_embed"] is True


def test_status_report_handoff_includes_sub_sections_and_defaults(tmp_path: Path) -> None:
    from aiorch.state.schema import WorkingSetEntry
    from aiorch.state.store import load_state, save_state

    init_context(tmp_path)
    empty_handoff = status_report(tmp_path)["handoff"]
    assert empty_handoff is not None
    assert empty_handoff["guardrails"] == []
    assert empty_handoff["known_issues"] == []
    assert empty_handoff["active_working_set"] == []
    assert "branch" in empty_handoff and "head_sha" in empty_handoff

    state = load_state(tmp_path)
    state.branch = "feat/polish"
    state.head_sha = "1234567890abcdef"
    state.guardrails = ["Keep 4-dep core", "Honor D5 boundary"]
    state.known_issues = ["Open VSX namespace pending"]
    state.active_working_set = [WorkingSetEntry(path="src/aiorch/status.py", purpose="Handoff payload")]
    save_state(tmp_path, state)

    handoff = status_report(tmp_path)["handoff"]
    assert handoff is not None
    assert handoff["objective"] == state.current_objective
    assert handoff["next_action"] == state.next_action
    assert handoff["stale_commits"] == 0
    assert handoff["branch"] == "feat/polish"
    assert handoff["head_sha"] == "1234567"
    assert handoff["guardrails"] == ["Keep 4-dep core", "Honor D5 boundary"]
    assert handoff["known_issues"] == ["Open VSX namespace pending"]
    assert handoff["active_working_set"] == [{"path": "src/aiorch/status.py", "purpose": "Handoff payload"}]


def test_status_report_cycle5_observability_projections_and_isolation(git_repo: Path) -> None:
    from aiorch.cache.semantic import cache_db_path, store_qa
    from aiorch.config import SetupConfig, save_local_runtime
    from aiorch.state.warm_context import refresh_warm_context, warm_context_path
    from tests.conftest import run_git

    # Uninitialized path never creates semantic_cache.db
    empty_rep = status_report(git_repo)
    assert not cache_db_path(git_repo).exists()
    assert empty_rep["setup"]["shell_guard"] is False
    assert empty_rep["offload"]["repo"]["cache"] == {
        "entries": 0,
        "fresh_entries": 0,
        "scoped_entries": 0,
        "stale_entries": 0,
    }
    assert empty_rep["offload"]["repo"]["compression_by_kind"] == {
        "shell": {"runs": 0, "net_tokens_saved": 0},
        "tier0": {"runs": 0, "net_tokens_saved": 0},
        "diff": {"runs": 0, "net_tokens_saved": 0},
        "log": {"runs": 0, "net_tokens_saved": 0},
    }

    init_context(git_repo, name="obs-repo")
    save_local_runtime(embed_backend="disabled")
    (git_repo / "app.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
    (git_repo / "stale.py").write_text("def old() -> int:\n    return 0\n", encoding="utf-8")
    run_git(git_repo, "add", ".")
    run_git(git_repo, "commit", "-m", "baseline")

    store_qa(git_repo, "What does run do?", "Returns 1.", related_files=["app.py"])
    store_qa(git_repo, "What does old do?", "Returns 0.", related_files=["stale.py"])
    (git_repo / "stale.py").write_text("def old() -> int:\n    return 9\n", encoding="utf-8")

    # Per-kind compression runs (error excluded, legacy v2 counted in runs with 0 net_saved)
    record_run(
        git_repo,
        RunMetrics(
            kind="shell", model="deterministic", raw_est_tokens=500, emitted_est_tokens=50, net_tokens_saved=450
        ),
    )
    record_run(
        git_repo,
        RunMetrics(
            kind="tier0", model="deterministic", raw_est_tokens=1000, emitted_est_tokens=20, net_tokens_saved=980
        ),
    )
    record_run(git_repo, RunMetrics(kind="diff", model="old", prompt_tokens=100, eval_tokens=50))
    record_run(git_repo, RunMetrics(kind="log", model="m", status="error", error="offline"))

    # Trigger DECISIONS.md context budget warning + generate fresh warm_context.json
    (context_dir(git_repo) / "DECISIONS.md").write_text("decision " * 4500, encoding="utf-8")
    refresh_warm_context(git_repo, force=True)

    cfg = GlobalConfig(setup=SetupConfig(shell_guard=True))
    rep = status_report(git_repo, cfg)
    assert rep["setup"] == {"shell_guard": True}
    assert rep["offload"]["repo"]["compression_by_kind"] == {
        "shell": {"runs": 1, "net_tokens_saved": 450},
        "tier0": {"runs": 1, "net_tokens_saved": 980},
        "diff": {"runs": 1, "net_tokens_saved": 0},
        "log": {"runs": 0, "net_tokens_saved": 0},
    }
    assert rep["offload"]["repo"]["cache"] == {
        "entries": 2,
        "fresh_entries": 1,
        "scoped_entries": 2,
        "stale_entries": 1,
    }
    warm = rep["handoff"]["warm_context"]
    assert warm["exists"] is True and warm["stale"] is False and warm["head_match"] is True
    assert warm["hot_symbols_count"] >= 1 and warm["cached_qa_topics_count"] >= 1
    assert rep["context_budget"]["warning_count"] >= 1
    assert any(d["target"] == ".ai-context/DECISIONS.md" for d in rep["context_budget"]["warning_details"])
    assert len(rep["context_budget"]["largest_items"]) >= 1

    # Corrupt semantic_cache.db and missing warm_context.json fail open cleanly
    cache_db_path(git_repo).write_bytes(b"not a sqlite db")
    warm_context_path(git_repo).unlink()
    degraded = status_report(git_repo, cfg)
    assert degraded["offload"]["repo"]["cache"] == {
        "entries": 0,
        "fresh_entries": 0,
        "scoped_entries": 0,
        "stale_entries": 0,
    }
    assert degraded["handoff"]["warm_context"]["exists"] is False
