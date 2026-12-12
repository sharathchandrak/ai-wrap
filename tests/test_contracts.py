"""Executable v1.0.0 contract freeze tests (schema, status JSON, MCP surface, hooks, D5 isolation)."""

from __future__ import annotations

import ast
import json
import socket
import sys
from pathlib import Path

import pytest

from aiorch.hooks import handle_session_start, handle_stop
from aiorch.mcp.server import PROTOCOL_VERSION
from aiorch.mcp.tools import build_server
from aiorch.state.schema import ProjectIdentity, SessionState, Stack
from aiorch.state.store import init_context
from aiorch.status import status_report

_REPO_ROOT = Path(__file__).resolve().parents[1]


def test_session_state_v1_contract() -> None:
    expected_fields = {
        "version",
        "project",
        "current_objective",
        "guardrails",
        "completed_steps",
        "active_working_set",
        "known_issues",
        "next_action",
        "active_provider",
        "ai_brief",
        "branch",
        "head_sha",
        "recent_commits",
        "working_tree_changes",
        "updated_at",
    }
    assert set(SessionState.model_fields) == expected_fields
    assert {s.value for s in Stack} == {"ts-next", "python", "mixed", "generic"}

    state = SessionState(project=ProjectIdentity(name="demo", stack=Stack.PYTHON))
    assert state.version == 1
    raw = json.loads(state.model_dump_json())
    assert set(raw) == expected_fields
    assert SessionState.model_validate(raw).project.name == "demo"

    # Forward compatibility: additive fields in future 1.x payloads are ignored cleanly.
    raw["future_additive_field"] = {"ok": True}
    parsed = SessionState.model_validate(raw)
    assert parsed.version == 1 and parsed.project.stack == Stack.PYTHON


def test_status_json_contract_zero_network(tmp_path: Path, git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def no_network(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("status_report() must never hit the network")

    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(socket.socket, "connect", no_network)

    expected_top = {
        "version",
        "preset",
        "failover_threshold",
        "providers",
        "active_cooldowns",
        "roi",
        "offload",
        "models",
        "proxy",
        "setup",
        "daily_savings",
        "recent",
        "handoff",
        "usage_summary",
        "context_budget",
    }

    uninit = status_report(tmp_path)
    assert set(uninit) == expected_top
    assert uninit["handoff"] is None

    init_context(git_repo, name="contract-repo")
    handle_session_start({"cwd": str(git_repo)}, fmt="claude")
    handle_stop({"cwd": str(git_repo)}, fmt="cursor")

    rep = status_report(git_repo)
    assert set(rep) == expected_top
    roi_keys = {
        "local_tokens",
        "cloud_tokens",
        "offload_ratio",
        "compression_tokens",
        "cache_hits",
        "cache_tokens_saved",
        "est_cost_saved_usd",
    }
    assert set(rep["roi"]) == roi_keys
    assert all(isinstance(rep["roi"][k], (int, float)) and not isinstance(rep["roi"][k], bool) for k in roi_keys)

    assert set(rep["offload"]) == {"repo", "global"}
    assert set(rep["offload"]["repo"]) == {
        "tokens_kept_out_of_cloud",
        "compression_runs",
        "compression_net_tokens_saved",
        "compression_local_compute_tokens",
        "compression_by_kind",
        "tier0_runs",
        "cache_hits",
        "cache_tokens_saved",
        "cache",
        "local_proxy_tokens",
        "cloud_proxy_tokens",
        "proxy_offload_ratio",
    }
    assert set(rep["offload"]["repo"]["compression_by_kind"]) >= {"shell", "tier0", "diff", "log"}
    assert set(rep["offload"]["repo"]["cache"]) == {
        "entries",
        "fresh_entries",
        "scoped_entries",
        "stale_entries",
    }
    assert set(rep["offload"]["global"]) == {
        "cloud_tracked",
        "cloud_24h_tokens",
        "cloud_24h_requests",
        "cloud_24h_cost_usd",
        "cloud_sources",
    }
    assert set(rep["models"]) == {
        "active_profile",
        "profile_source",
        "router",
        "coder",
        "heavy",
        "embed_model",
        "ollama_base_url",
        "backend",
        "base_url",
        "embed_backend",
        "embed_base_url",
        "capabilities",
        "cache_partition",
    }
    assert set(rep["models"]["capabilities"]) == {
        "backend",
        "can_pull",
        "can_inspect_loaded",
        "can_switch_model",
        "can_switch_embed",
        "can_embed",
    }
    assert set(rep["models"]["cache_partition"]) == {"model", "prefix_scheme"}
    assert set(rep["handoff"]) == {
        "objective",
        "next_action",
        "active_provider",
        "stale_commits",
        "branch",
        "head_sha",
        "guardrails",
        "known_issues",
        "active_working_set",
        "last_verification",
        "hook_receipt",
        "warm_context",
    }
    assert isinstance(rep["handoff"]["hook_receipt"], dict)
    assert set(rep["handoff"]["warm_context"]) == {
        "exists",
        "stale",
        "head_match",
        "generated_at",
        "hot_symbols_count",
        "hot_symbols_chars",
        "cached_qa_topics_count",
        "dirty_files_count",
    }
    assert set(rep["proxy"]) == {"has_cloud_providers"}
    assert set(rep["setup"]) == {"shell_guard"}
    assert isinstance(rep["setup"]["shell_guard"], bool)
    assert set(rep["recent"]) == {"requests", "compressions"}
    assert set(rep["usage_summary"]) == {"totals_24h", "windows", "runaway_alerts"}
    assert set(rep["context_budget"]) == {
        "total_tokens",
        "window_tokens",
        "utilization_pct",
        "warning_count",
        "warnings",
        "warning_details",
        "largest_items",
    }


def test_mcp_surface_contract_25_tools_5_resources_1_prompt(git_repo: Path) -> None:
    init_context(git_repo, name="mcp-contract")
    srv = build_server(git_repo)

    init_res = srv.handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init_res is not None and init_res["result"]["protocolVersion"] == PROTOCOL_VERSION

    tools = srv.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})["result"]["tools"]
    model_tools = {
        "get_handoff",
        "get_architecture",
        "get_decisions",
        "update_handoff",
        "record_decision",
        "compress_diff",
        "compress_log",
        "get_status",
        "run_tier0",
        "cache_lookup",
        "cache_store",
        "open_dashboard",
        "get_repo_map",
        "sync_ide",
        "doctor",
        "get_usage",
        "get_context_budget",
        "get_history",
    }
    app_tools = {
        "app_refresh_status",
        "app_set_preset",
        "app_clear_cooldown",
        "app_set_cooldown",
        "app_prepare_resume",
        "app_probe_models",
        "app_set_models",
    }
    by_name = {t["name"]: t for t in tools}
    assert len(tools) == 25 and set(by_name) == (model_tools | app_tools)

    required_map = {
        "record_decision": ["title", "decision"],
        "compress_log": ["log_text"],
        "cache_lookup": ["question"],
        "cache_store": ["question", "answer"],
        "app_set_preset": ["preset"],
        "app_clear_cooldown": ["provider"],
        "app_set_cooldown": ["provider"],
    }
    for name, spec in by_name.items():
        schema = spec["inputSchema"]
        assert "path" in schema.get("properties", {}), name
        assert list(schema.get("required") or []) == required_map.get(name, []), name
        ann = spec.get("annotations") or {}
        assert ann.get("destructiveHint") is False and ann.get("openWorldHint") is False, name
        if name in app_tools:
            assert spec.get("_meta") == {"ui": {"visibility": ["app"]}}, name
        elif name == "open_dashboard":
            meta = spec.get("_meta") or {}
            assert meta.get("ui") == {"resourceUri": "ui://ai-wrap/status.html"}
            eps = (meta.get("com.google.antigravity/ui") or {}).get("entrypoints") or []
            assert {e.get("type"): e.get("title") for e in eps} == {"aux_pane": "ai-wrap", "global": "ai-wrap"}
        else:
            assert (spec.get("_meta") or {}).get("ui", {}).get("visibility") != ["app"], name

    resources = srv.handle_message({"jsonrpc": "2.0", "id": 3, "method": "resources/list", "params": {}})["result"][
        "resources"
    ]
    assert {r["uri"]: r["mimeType"] for r in resources} == {
        "ai-context://handoff": "text/markdown",
        "ai-context://architecture": "text/markdown",
        "ai-context://decisions": "text/markdown",
        "ai-context://session-state": "application/json",
        "ui://ai-wrap/status.html": "text/html;profile=mcp-app",
    }

    prompts = srv.handle_message({"jsonrpc": "2.0", "id": 4, "method": "prompts/list", "params": {}})["result"][
        "prompts"
    ]
    assert len(prompts) == 1 and prompts[0]["name"] == "handoff_brief" and prompts[0]["arguments"] == []


def test_hook_receipt_v1_contract(git_repo: Path) -> None:
    init_context(git_repo, name="receipt-contract")
    handle_session_start({"cwd": str(git_repo)}, fmt="antigravity")
    handle_stop({"cwd": str(git_repo)}, fmt="codex")

    receipt = json.loads((git_repo / ".ai-context" / "local" / "last_hook.json").read_text(encoding="utf-8"))
    assert receipt["schema_version"] == 1
    assert set(receipt) == {"schema_version", "ts", "event", "session_start", "stop"}
    assert receipt["event"] == "stop"
    assert set(receipt["session_start"]) == {"ts", "format", "injected_chars", "truncated"}
    assert set(receipt["stop"]) == {"ts", "format", "shims_refreshed"}


def _imported_targets(py_file: Path, *, top_level_only: bool = False) -> list[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    nodes = tree.body if top_level_only else ast.walk(tree)
    targets: list[str] = []
    for node in nodes:
        if isinstance(node, ast.Import):
            targets.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if node.level > 0:
                targets.extend(f".{mod}:{alias.name}" for alias in node.names)
            else:
                targets.append(mod)
    return targets


def test_d5_isolation_and_pure_stdlib_hooks_contract() -> None:
    src_pkg = _REPO_ROOT / "src" / "aiorch"
    d5_files: list[Path] = [src_pkg / "hooks.py"]
    for sub in ("state", "compress", "cache", "telemetry", "system", "mcp"):
        d5_files.extend((src_pkg / sub).rglob("*.py"))

    for py_file in d5_files:
        for target in _imported_targets(py_file):
            root_mod = target.split(".", 1)[0]
            assert not target.startswith(("aiorch.proxy", "aiorch.router")), f"{py_file}: forbidden import {target}"
            assert root_mod not in {"fastapi", "uvicorn"}, f"{py_file}: forbidden proxy dep {target}"
            if target.startswith("."):
                assert not any(bad in target for bad in (".proxy", ".router", ":proxy", ":router")), (
                    f"{py_file}: forbidden relative import {target}"
                )

    for stdlib_file, allowed_extra in (
        (src_pkg / "hooks.py", {"aiorch.compress.filtering"}),
        (src_pkg / "compress" / "filtering.py", set()),
    ):
        for target in _imported_targets(stdlib_file, top_level_only=True):
            if target == "__future__" or target in allowed_extra:
                continue
            top = target.split(".", 1)[0]
            assert top in sys.stdlib_module_names, f"{stdlib_file}: non-stdlib import {target}"
