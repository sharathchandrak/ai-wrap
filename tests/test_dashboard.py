from __future__ import annotations

import re
from pathlib import Path

from aiorch.config import GlobalConfig, LocalRuntimeConfig, load_global_config
from aiorch.telemetry.db import get_cooldown, set_cooldown
from tests.test_proxy_app import _cfg, _client, _ok_json


def test_dashboard_page_and_status_api(tmp_path: Path) -> None:
    client, _ = _client(tmp_path, {"local": _ok_json}, _cfg())
    page = client.get("/dashboard")
    assert page.status_code == 200
    assert "ai-wrap dashboard" in page.text
    assert page.headers["content-type"].startswith("text/html")

    status = client.get("/api/status").json()
    assert status["preset"] == "max_quality"
    assert "roi" in status and "recent" in status
    assert set(status["providers"]) == {"claude", "gemini", "local"}


def test_preset_toggle_applies_and_persists(tmp_path: Path) -> None:
    client, _ = _client(tmp_path, {"local": _ok_json}, _cfg())
    resp = client.post("/api/preset", json={"preset": "quota_saver"})
    assert resp.status_code == 200
    assert client.get("/api/status").json()["preset"] == "quota_saver"
    assert load_global_config().routing.preset == "quota_saver"  # isolated AI_WRAP_HOME

    bad = client.post("/api/preset", json={"preset": "nonsense"})
    assert bad.status_code == 400


def test_cooldown_clear_endpoint(tmp_path: Path) -> None:
    set_cooldown(tmp_path, "claude", 300, "test")
    client, _ = _client(tmp_path, {"local": _ok_json}, _cfg())
    resp = client.post("/api/cooldowns/claude/clear")
    assert resp.json() == {"ok": True, "provider": "claude", "cleared": True}
    assert get_cooldown(tmp_path, "claude") is None
    assert client.post("/api/cooldowns/claude/clear").json()["cleared"] is False


def test_dashboard_emits_per_request_nonced_csp_and_no_store(tmp_path: Path) -> None:
    client, _ = _client(tmp_path, {"local": _ok_json}, _cfg())
    first = client.get("/dashboard")
    second = client.get("/dashboard")
    assert first.status_code == 200 and second.status_code == 200
    assert first.headers.get("cache-control") == "no-store"
    csp1 = first.headers.get("content-security-policy", "")
    csp2 = second.headers.get("content-security-policy", "")
    assert "default-src 'none'" in csp1
    assert "connect-src 'self'" in csp1
    assert "frame-ancestors 'none'" in csp1
    m1 = re.search(r"script-src 'nonce-([^']+)'", csp1)
    m2 = re.search(r"script-src 'nonce-([^']+)'", csp2)
    assert m1 is not None and m2 is not None
    nonce1, nonce2 = m1.group(1), m2.group(1)
    assert nonce1 != nonce2
    assert f'<script nonce="{nonce1}">' in first.text
    assert "__CSP_NONCE__" not in first.text


def test_dashboard_and_status_expose_local_runtime_fields(tmp_path: Path) -> None:
    cfg = GlobalConfig(local_runtime=LocalRuntimeConfig(backend="none", embed_backend="disabled"))
    client, _ = _client(tmp_path, {}, cfg)
    status = client.get("/api/status").json()
    assert status["models"]["backend"] == "none"
    assert status["models"]["base_url"] == ""
    assert status["models"]["embed_backend"] == "disabled"
    assert status["models"]["capabilities"]["can_embed"] is False
    assert "local" not in status["providers"]

    page = client.get("/dashboard").text
    assert "m.backend" in page and "m.embed_backend" in page


def test_dashboard_and_status_expose_handoff_sub_sections(tmp_path: Path) -> None:
    from aiorch.state.schema import WorkingSetEntry
    from aiorch.state.store import init_context, load_state, save_state

    init_context(tmp_path)
    state = load_state(tmp_path)
    state.branch = "main"
    state.head_sha = "abcdef123456"
    state.guardrails = ["Preserve D5 boundary"]
    state.known_issues = ["None"]
    state.active_working_set = [WorkingSetEntry(path="src/aiorch/status.py", purpose="Status")]
    save_state(tmp_path, state)

    client, _ = _client(tmp_path, {"local": _ok_json}, _cfg())
    page = client.get("/dashboard").text
    assert "handoff-details" in page
    assert "guardrails" in page
    assert "active_working_set" in page
    assert "known_issues" in page

    handoff = client.get("/api/status").json()["handoff"]
    assert handoff["branch"] == "main"
    assert handoff["head_sha"] == "abcdef1"
    assert handoff["guardrails"] == ["Preserve D5 boundary"]
    assert handoff["known_issues"] == ["None"]
    assert handoff["active_working_set"] == [{"path": "src/aiorch/status.py", "purpose": "Status"}]


def test_dashboard_and_status_expose_cycle5_observability_fields(tmp_path: Path) -> None:
    from aiorch.state.store import init_context

    init_context(tmp_path)
    client, _ = _client(tmp_path, {"local": _ok_json}, _cfg())
    page = client.get("/dashboard").text
    for marker in (
        "warm-guard-status",
        "kind-breakdown",
        "cache-breakdown",
        "context-details",
        "compression_by_kind",
        "warm_context",
        "shell_guard",
        "warning_details",
        "formatDurationMs",
        "not_applicable",
        "!String(d.message",
    ):
        assert marker in page, marker

    status = client.get("/api/status").json()
    assert status["setup"] == {"shell_guard": False}
    assert status["handoff"]["warm_context"]["exists"] is True
    assert set(status["offload"]["repo"]["compression_by_kind"]) >= {"shell", "tier0", "diff", "log"}
    assert set(status["offload"]["repo"]["cache"]) == {
        "entries",
        "fresh_entries",
        "scoped_entries",
        "stale_entries",
    }
    assert "warning_details" in status["context_budget"] and "largest_items" in status["context_budget"]
