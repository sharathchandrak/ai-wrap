from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import httpx
from typer.testing import CliRunner

from aiorch.cli import app
from aiorch.config import GlobalConfig, ProviderConfig, SubscriptionConfig
from aiorch.proxy.adapters.base import extract_rate_limit_headers
from aiorch.telemetry.db import connect_global, global_db_path, record_rate_limit_snapshot, record_request
from aiorch.telemetry.usage import (
    detect_runaway_loops,
    estimate_cost_usd,
    log_manual_usage,
    sync_claude_code_usage,
    usage_report,
)


def test_global_schema_migration_adds_columns_to_legacy_db(tmp_path: Path) -> None:
    gdb = global_db_path()
    gdb.parent.mkdir(parents=True, exist_ok=True)
    # Create legacy v0.6.0 quota_events table without new columns
    with sqlite3.connect(gdb) as conn:
        conn.executescript(
            """
            CREATE TABLE quota_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                provider TEXT NOT NULL,
                prompt_tokens INTEGER DEFAULT 0,
                completion_tokens INTEGER DEFAULT 0
            );
            INSERT INTO quota_events (ts, provider, prompt_tokens, completion_tokens)
            VALUES ('2026-12-08T00:00:00+00:00', 'claude', 100, 50);
            """
        )

    with connect_global() as gconn:
        cols = {str(r[1]) for r in gconn.execute("PRAGMA table_info(quota_events)").fetchall()}
    assert {"project", "subscription", "model", "client_tag", "est_cost_usd", "source"} <= cols


def test_multi_window_usage_per_project_pricing_and_runaway(tmp_path: Path) -> None:
    repo_a = tmp_path / "repo-alpha"
    repo_b = tmp_path / "repo-beta"
    repo_a.mkdir()
    repo_b.mkdir()

    cfg = GlobalConfig(
        providers={
            "claude": ProviderConfig(adapter="anthropic", model="claude-sonnet-4-5", subscription="claude_pro"),
        },
        subscriptions={
            "claude_pro": SubscriptionConfig(
                providers=["claude"],
                window_1h_tokens=10_000,
                window_5h_tokens=50_000,
                daily_tokens=100_000,
                weekly_tokens=500_000,
                monthly_budget_usd=20.0,
                reset_day=1,
            )
        },
    )
    assert estimate_cost_usd("claude-sonnet-4-5", 1_000_000, 0) == 3.0
    assert estimate_cost_usd("qwen2.5-coder:3b", 10_000, 10_000, is_local=True) == 0.0

    record_request(
        repo_a,
        provider="claude",
        model="claude-sonnet-4-5",
        status=200,
        prompt_tokens=2000,
        completion_tokens=1000,
        subscription="claude_pro",
        client_tag="claude-code",
        est_cost_usd=estimate_cost_usd("claude-sonnet-4-5", 2000, 1000),
    )
    record_request(
        repo_b,
        provider="claude",
        model="claude-sonnet-4-5",
        status=200,
        prompt_tokens=500,
        completion_tokens=500,
        subscription="claude_pro",
        client_tag="cursor",
        est_cost_usd=estimate_cost_usd("claude-sonnet-4-5", 500, 500),
    )

    rep = usage_report(repo_a, cfg=cfg, group_by="project", since="24h")
    assert rep["totals"]["total_tokens"] == 4000
    assert [b["key"] for b in rep["breakdown"]] == ["repo-alpha", "repo-beta"]
    win_names = {w["window"] for w in rep["windows"]}
    assert {"1h", "5h", "24h", "7d", "monthly"} <= win_names

    # Runaway loop detection (>= 30 requests in 5 min)
    for _ in range(30):
        log_manual_usage("claude_pro", tokens=100, project="repo-loop", provider="claude")
    alerts = detect_runaway_loops(window_minutes=5, req_threshold=30)
    assert any(a["project"] == "repo-loop" and a["requests"] >= 30 for a in alerts)


def test_claude_code_jsonl_sync_dedup_and_cli_usage(tmp_path: Path) -> None:
    claude_dir = tmp_path / ".claude"
    proj_dir = claude_dir / "projects" / "my-proj"
    proj_dir.mkdir(parents=True)
    jsonl = proj_dir / "session.jsonl"
    lines = [
        json.dumps(
            {
                "timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                "cwd": "/work/demo-app",
                "message": {
                    "id": "msg_001",
                    "model": "claude-sonnet-4-5",
                    "content": [{"type": "text", "text": "SECRET_PROMPT_NEVER_STORE"}],
                    "usage": {"input_tokens": 120, "cache_read_input_tokens": 30, "output_tokens": 40},
                },
            }
        ),
        "{not-json",
    ]
    jsonl.write_text("\n".join(lines) + "\n", encoding="utf-8")

    first = sync_claude_code_usage(claude_dir=claude_dir)
    assert first["events_imported"] == 1 and first["tokens_imported"] == 190
    second = sync_claude_code_usage(claude_dir=claude_dir)
    assert second["events_imported"] == 0  # idempotent dedup

    with connect_global() as gconn:
        dump = str(gconn.execute("SELECT * FROM quota_events").fetchall())
    assert "SECRET_PROMPT_NEVER_STORE" not in dump

    runner = CliRunner()
    res_log = runner.invoke(app, ["usage", "log", "cursor", "--tokens", "500", "--cost", "0.25", "--project", "demo"])
    assert res_log.exit_code == 0, res_log.output
    res_json = runner.invoke(app, ["usage", "--path", str(tmp_path), "--by", "project", "--json"])
    assert res_json.exit_code == 0, res_json.output
    parsed = json.loads(res_json.output)
    assert parsed["totals"]["total_tokens"] == 690


def test_rate_limit_header_extraction_and_snapshot(tmp_path: Path) -> None:
    headers = httpx.Headers(
        {
            "anthropic-ratelimit-requests-remaining": "42",
            "anthropic-ratelimit-requests-limit": "50",
            "anthropic-ratelimit-tokens-remaining": "180000",
            "anthropic-ratelimit-tokens-limit": "200000",
            "anthropic-ratelimit-requests-reset": "2026-12-08T12:00:00Z",
        }
    )
    parsed = extract_rate_limit_headers(headers)
    assert parsed is not None
    record_rate_limit_snapshot("claude", **parsed)
    rep = usage_report(tmp_path)
    assert rep["rate_limits"]["claude"]["remaining_requests"] == 42


def test_usage_report_empty_db_has_sources_and_excludes_local_ollama(tmp_path: Path) -> None:
    empty_rep = usage_report(tmp_path)
    assert empty_rep["sources"] == []

    cfg = GlobalConfig(
        providers={
            "claude": ProviderConfig(adapter="anthropic", model="claude-sonnet-4-5", subscription="mixed_sub"),
            "remote_ollama": ProviderConfig(
                adapter="ollama", base_url="http://10.0.0.2:11434/v1", hourly_token_cap=100
            ),
        },
        subscriptions={
            "mixed_sub": SubscriptionConfig(providers=["claude", "remote_ollama"], window_1h_tokens=10_000),
        },
    )
    # Seed legacy quota_events rows including local + remote_ollama under mixed_sub and a cloud row
    with connect_global() as gconn:
        now_iso = datetime.now(UTC).isoformat()
        for idx, prov in enumerate(["local", "remote_ollama"]):
            for _ in range(32):
                gconn.execute(
                    "INSERT INTO quota_events"
                    " (ts, provider, prompt_tokens, completion_tokens, project, subscription, model, client_tag,"
                    " est_cost_usd, source) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (now_iso, prov, 5000, 1000, f"local-{idx}", "mixed_sub", "qwen", "proxy", 0.0, "proxy"),
                )
        gconn.execute(
            "INSERT INTO quota_events"
            " (ts, provider, prompt_tokens, completion_tokens, project, subscription, model, client_tag,"
            " est_cost_usd, source) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (now_iso, "claude", 1000, 500, "cloud-proj", "mixed_sub", "claude-sonnet-4-5", "cli", 0.01, "claude_code"),
        )

    rep = usage_report(tmp_path, cfg=cfg)
    assert rep["totals"]["total_tokens"] == 1500
    assert rep["totals"]["requests"] == 1
    assert rep["sources"] == ["claude_code"]
    assert rep["runaway_alerts"] == []
    assert all(w["name"] != "remote_ollama" for w in rep["windows"])
    sub_win = [w for w in rep["windows"] if w["name"] == "mixed_sub"]
    assert len(sub_win) == 1 and sub_win[0]["used"] == 1500


def test_usage_include_local_surfaces_repo_failover_requests_only_when_opted_in(git_repo: Path) -> None:
    from aiorch.config import global_config_path
    from aiorch.state.store import init_context

    init_context(git_repo)
    record_request(
        git_repo,
        provider="local",
        model="qwen2.5-coder:3b",
        status=200,
        failover_from="claude",
        prompt_tokens=120,
        completion_tokens=45,
        is_local=True,
    )
    record_request(git_repo, provider="local", model="qwen2.5-coder:3b", status=500, is_local=True)

    # Default report excludes local proxy tokens even when global DB doesn't exist yet.
    default_rep = usage_report(git_repo)
    assert default_rep["totals"]["requests"] == 0
    assert default_rep["totals"]["total_tokens"] == 0

    local_only = usage_report(git_repo, include_local=True)
    assert local_only["totals"]["requests"] == 1
    assert local_only["totals"]["total_tokens"] == 165
    assert local_only["totals"]["est_cost_usd"] == 0.0
    assert local_only["sources"] == ["local_proxy"]
    assert local_only["breakdown"][0]["key"] == "local"

    # Also verify merging with cloud usage and CLI --include-local --json.
    cfg_path = global_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(
        '[providers.claude]\nadapter = "anthropic"\nmodel = "claude-sonnet-4-5"\nhourly_request_cap = 5\n',
        encoding="utf-8",
    )
    record_request(
        git_repo,
        provider="claude",
        model="claude-sonnet-4-5",
        status=200,
        prompt_tokens=200,
        completion_tokens=50,
    )
    cli_res = CliRunner().invoke(app, ["usage", "--path", str(git_repo), "--include-local", "--json"])
    assert cli_res.exit_code == 0, cli_res.output
    cli_data = json.loads(cli_res.output)
    assert cli_data["totals"]["requests"] == 2
    assert cli_data["totals"]["total_tokens"] == 415
    assert cli_data["sources"] == ["local_proxy", "proxy"]
    assert {b["key"] for b in cli_data["breakdown"]} == {"claude", "local"}
    assert len(cli_data["windows"]) >= 1
    assert all(w["name"] != "local" for w in cli_data["windows"])
