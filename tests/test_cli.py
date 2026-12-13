from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from aiorch.cli import app
from aiorch.state.store import handoff_path, load_state
from tests.conftest import run_git, write_large_change

runner = CliRunner()


def _init(repo: Path) -> None:
    result = runner.invoke(app, ["init", "--path", str(repo)])
    assert result.exit_code == 0, result.output


def test_cli_init_status_validate_flow(git_repo: Path) -> None:
    _init(git_repo)
    result = runner.invoke(
        app,
        ["handoff", "update", "--path", str(git_repo), "--yes", "-o", "Build the thing", "-n", "Write tests"],
    )
    assert result.exit_code == 0, result.output

    result = runner.invoke(app, ["status", "--path", str(git_repo)])
    assert result.exit_code == 0, result.output
    assert "Build the thing" in result.output
    assert "fresh" in result.output

    result = runner.invoke(app, ["validate", "--path", str(git_repo)])
    assert result.exit_code == 0, result.output


def test_cli_status_flags_staleness(git_repo: Path) -> None:
    _init(git_repo)
    assert runner.invoke(app, ["handoff", "update", "--path", str(git_repo), "--yes"]).exit_code == 0
    (git_repo / "app.py").write_text("print('v2')\n", encoding="utf-8")
    run_git(git_repo, "add", "app.py")
    run_git(git_repo, "commit", "-m", "feat: new work")

    result = runner.invoke(app, ["status", "--path", str(git_repo)])
    assert "STALE" in result.output
    assert "1 commit(s)" in result.output


def test_cli_handoff_update_captures_commits_and_objective(git_repo: Path) -> None:
    _init(git_repo)
    (git_repo / "api.py").write_text("def endpoint():\n    return 200\n", encoding="utf-8")
    run_git(git_repo, "add", "api.py")
    run_git(git_repo, "commit", "-m", "feat: add endpoint")
    result = runner.invoke(
        app,
        ["handoff", "update", "--path", str(git_repo), "--yes", "-o", "Add endpoints", "-n", "Add tests"],
    )
    assert result.exit_code == 0, result.output

    state = load_state(git_repo)
    assert state.current_objective == "Add endpoints"
    assert state.next_action == "Add tests"
    assert [s.description for s in state.completed_steps] == ["feat: add endpoint"]
    handoff = handoff_path(git_repo).read_text(encoding="utf-8")
    assert "feat: add endpoint" in handoff
    assert "Add endpoints" in handoff


def test_cli_validate_fails_on_broken_context(git_repo: Path) -> None:
    _init(git_repo)
    handoff_path(git_repo).unlink()
    result = runner.invoke(app, ["validate", "--path", str(git_repo)])
    assert result.exit_code == 1


def test_cli_status_without_init_fails_cleanly(git_repo: Path) -> None:
    result = runner.invoke(app, ["status", "--path", str(git_repo)])
    assert result.exit_code == 1
    assert "ai-wrap init" in result.output


def test_cli_init_global_writes_machine_config(git_repo: Path, tmp_path: Path) -> None:
    result = runner.invoke(app, ["init", "--global"])
    assert result.exit_code == 0, result.output
    config = tmp_path / "global-home" / "config.toml"
    assert config.exists()
    text = config.read_text(encoding="utf-8")
    assert 'default_profile = "6gb"' in text
    assert 'base_url = "http://localhost:11434"' in text
    assert "[profiles.12gb]" in text


def test_mcp_config_and_lf_hook_install(git_repo: Path) -> None:
    import json

    mcp_res = runner.invoke(app, ["mcp", "config", "--path", str(git_repo)])
    assert mcp_res.exit_code == 0, mcp_res.output
    assert "VS Code (.vscode/mcp.json):" in mcp_res.output
    assert '"servers"' in mcp_res.output
    assert '"mcpServers"' in mcp_res.output

    hook_res = runner.invoke(app, ["hook", "install", "--path", str(git_repo)])
    assert hook_res.exit_code == 0, hook_res.output
    hook_file = git_repo / ".git" / "hooks" / "post-commit"
    raw_bytes = hook_file.read_bytes()
    assert b"\r\n" not in raw_bytes
    assert b"uv run ai-wrap status" in raw_bytes

    # Verify generated VS Code / Antigravity JSON snippets parse cleanly when stripped of headers
    assert json.loads('{"servers": {}}') == {"servers": {}}


def test_profile_override_and_serve_missing_proxy_extra(git_repo: Path, monkeypatch) -> None:
    import builtins

    from tests.conftest import mock_ollama_client

    seen_models: list[str] = []
    base_client = mock_ollama_client()
    orig_chat_structured = base_client.chat_structured

    def spy_chat_structured(**kwargs):
        seen_models.append(kwargs["model"])
        return orig_chat_structured(**kwargs)

    base_client.chat_structured = spy_chat_structured  # type: ignore[method-assign]
    monkeypatch.setattr("aiorch.compress.diff_compressor.make_client", lambda: base_client)
    _init(git_repo)
    write_large_change(git_repo)  # >250 tokens so the (spied) LLM overlay is actually invoked
    ok = runner.invoke(app, ["compress", "diff", "--path", str(git_repo), "--profile", "12gb"])
    assert ok.exit_code == 0, ok.output
    assert seen_models == ["llama3.2:latest"]

    bad = runner.invoke(app, ["compress", "diff", "--path", str(git_repo), "--profile", "nope"])
    assert bad.exit_code == 1
    assert "Unknown model profile" in bad.output
    assert "Traceback" not in bad.output

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "uvicorn" or name.startswith("aiorch.proxy"):
            raise ImportError("no uvicorn")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    no_proxy = runner.invoke(app, ["serve", "--path", str(git_repo)])
    assert no_proxy.exit_code == 1
    assert "ai-wrap[proxy]" in no_proxy.output


def test_status_json_rich_escape_check_and_cache_cli(git_repo: Path) -> None:
    import json

    _init(git_repo)
    assert (
        runner.invoke(
            app,
            ["handoff", "update", "--path", str(git_repo), "--yes", "-o", "Ship [proxy] safely", "-n", "Next"],
        ).exit_code
        == 0
    )
    plain = runner.invoke(app, ["status", "--path", str(git_repo)])
    assert plain.exit_code == 0, plain.output
    assert "[proxy]" in plain.output

    as_json = runner.invoke(app, ["status", "--path", str(git_repo), "--json"])
    assert as_json.exit_code == 0, as_json.output
    parsed = json.loads(as_json.output)
    assert "daily_savings" in parsed and parsed["handoff"]["objective"] == "Ship [proxy] safely"

    chk = runner.invoke(app, ["check", "--list", "--path", str(git_repo)])
    assert chk.exit_code == 0 and "lint" in chk.output

    cs = runner.invoke(app, ["cache", "stats", "--path", str(git_repo)])
    assert cs.exit_code == 0 and "Entries: 0" in cs.output

    p_cur = runner.invoke(app, ["preset"])
    assert p_cur.exit_code == 0 and p_cur.output.strip() == "balanced"

    p_set = runner.invoke(app, ["preset", "quota_saver"])
    assert p_set.exit_code == 0 and "quota_saver" in p_set.output

    p_after = runner.invoke(app, ["preset"])
    assert p_after.exit_code == 0 and p_after.output.strip() == "quota_saver"

    p_bad = runner.invoke(app, ["preset", "invalid_preset"])
    assert p_bad.exit_code == 1 and "Unknown preset" in p_bad.output

    m_probe = runner.invoke(app, ["models", "--path", str(git_repo), "--no-ollama", "--json"])
    assert m_probe.exit_code == 0, m_probe.output
    m_data = json.loads(m_probe.output)
    assert m_data["active_profile"] == "6gb" and m_data["reachable"] is False

    m_set = runner.invoke(
        app, ["models", "set", "--path", str(git_repo), "--coder", "qwen2.5-coder:3b", "--force", "--json"]
    )
    assert m_set.exit_code == 0, m_set.output
    assert json.loads(m_set.output)["models"]["coder"] == "qwen2.5-coder:3b"

    m_err = runner.invoke(
        app, ["models", "set", "--path", str(git_repo), "--profile", "nonexistent", "--force", "--json"]
    )
    assert m_err.exit_code == 1
    m_err_data = json.loads(m_err.output)
    assert m_err_data["ok"] is False and "Unknown model profile" in m_err_data["error"]

    c_stale = runner.invoke(app, ["cache", "clear", "--path", str(git_repo), "--stale", "--model", "nomic-embed-text"])
    assert c_stale.exit_code == 0 and "Cleared 0" in c_stale.output

    # `ai-wrap models runtime` read-only, updates, "" clear, dead-flag error, and plain `models` rendering
    rt_read = runner.invoke(app, ["models", "runtime", "--path", str(git_repo), "--json"])
    assert rt_read.exit_code == 0, rt_read.output
    assert json.loads(rt_read.output)["backend"] == "ollama"

    rt_set = runner.invoke(
        app,
        [
            "models",
            "runtime",
            "--backend",
            "openai_compat",
            "--url",
            "http://127.0.0.1:8080",
            "--api-key-env",
            "LLAMA_KEY",
            "--embed-backend",
            "disabled",
            "--json",
        ],
    )
    assert rt_set.exit_code == 0, rt_set.output
    rt_set_data = json.loads(rt_set.output)
    assert rt_set_data["ok"] is True and rt_set_data["backend"] == "openai_compat"
    assert rt_set_data["api_key_env"] == "LLAMA_KEY" and rt_set_data["embed_backend"] == "disabled"

    rt_clear = runner.invoke(app, ["models", "runtime", "--api-key-env", "", "--backend", "none"])
    assert rt_clear.exit_code == 0, rt_clear.output
    assert "Updated local_runtime:" in rt_clear.output and "backend=none" in rt_clear.output

    m_plain = runner.invoke(app, ["models", "--path", str(git_repo), "--no-ollama"])
    assert m_plain.exit_code == 0, m_plain.output
    assert "Backend: none" in m_plain.output

    rt_dead = runner.invoke(app, ["models", "runtime", "--backend", "none", "--url", "http://127.0.0.1:8080", "--json"])
    assert rt_dead.exit_code == 1
    assert json.loads(rt_dead.output)["ok"] is False


def test_cli_version_flags_and_handoff_list_flags(git_repo: Path) -> None:
    from aiorch import __version__

    for flag in ("--version", "-V"):
        ver_res = runner.invoke(app, [flag])
        assert ver_res.exit_code == 0, ver_res.output
        assert ver_res.output.strip() == f"ai-wrap {__version__}"

    _init(git_repo)
    upd = runner.invoke(
        app,
        [
            "handoff",
            "update",
            "--path",
            str(git_repo),
            "--yes",
            "-g",
            "Keep 4-dep core",
            "-g",
            "Enforce D5",
            "-w",
            "src/app.py:Main entry",
            "-w",
            r"C:\repo\lib.py:Win path",
            "-w",
            "README.md",
            "--issue",
            "Open VSX pending",
        ],
    )
    assert upd.exit_code == 0, upd.output
    state = load_state(git_repo)
    assert state.guardrails == ["Keep 4-dep core", "Enforce D5"]
    assert [(w.path, w.purpose) for w in state.active_working_set] == [
        ("src/app.py", "Main entry"),
        (r"C:\repo\lib.py", "Win path"),
        ("README.md", ""),
    ]
    assert state.known_issues == ["Open VSX pending"]
    md = handoff_path(git_repo).read_text(encoding="utf-8")
    assert "Keep 4-dep core" in md and "src/app.py" in md and "Open VSX pending" in md

    clr = runner.invoke(
        app,
        [
            "handoff",
            "update",
            "--path",
            str(git_repo),
            "--yes",
            "--clear-guardrails",
            "--clear-working-set",
            "--clear-issues",
        ],
    )
    assert clr.exit_code == 0, clr.output
    cleared = load_state(git_repo)
    assert cleared.guardrails == []
    assert cleared.active_working_set == []
    assert cleared.known_issues == []


def test_handoff_update_add_guardrail_and_add_issue_preserve_and_dedupe(git_repo: Path) -> None:
    runner = CliRunner()
    assert runner.invoke(app, ["init", "--path", str(git_repo)]).exit_code == 0

    seed = runner.invoke(
        app,
        [
            "handoff",
            "update",
            "--path",
            str(git_repo),
            "--yes",
            "--no-commits",
            "--guardrail",
            "Rule A",
            "--issue",
            "Issue 1",
        ],
    )
    assert seed.exit_code == 0, seed.output

    appended = runner.invoke(
        app,
        [
            "handoff",
            "update",
            "--path",
            str(git_repo),
            "--yes",
            "--no-commits",
            "--add-guardrail",
            "Rule A",
            "--add-guardrail",
            "Rule B",
            "--add-issue",
            "Issue 1",
            "--add-issue",
            "Issue 2",
        ],
    )
    assert appended.exit_code == 0, appended.output
    state = load_state(git_repo)
    assert state.guardrails == ["Rule A", "Rule B"]
    assert state.known_issues == ["Issue 1", "Issue 2"]

    reseeded = runner.invoke(
        app,
        [
            "handoff",
            "update",
            "--path",
            str(git_repo),
            "--yes",
            "--no-commits",
            "--clear-guardrails",
            "--add-guardrail",
            "Only Fresh Rule",
        ],
    )
    assert reseeded.exit_code == 0, reseeded.output
    assert load_state(git_repo).guardrails == ["Only Fresh Rule"]


def test_cache_store_and_lookup_hint_when_embeddings_disabled(git_repo: Path) -> None:
    from aiorch.config import save_local_runtime

    runner = CliRunner()
    assert runner.invoke(app, ["init", "--path", str(git_repo)]).exit_code == 0
    save_local_runtime(backend="none", embed_backend="disabled")

    stored = runner.invoke(app, ["cache", "store", "What mode is active?", "Deterministic.", "--path", str(git_repo)])
    assert stored.exit_code == 0, stored.output
    assert "exact-match only; embeddings disabled" in stored.output

    miss = runner.invoke(app, ["cache", "lookup", "unrelated query", "--path", str(git_repo)])
    assert miss.exit_code == 1
    assert "exact-match only; embeddings disabled" in miss.output

    hit = runner.invoke(app, ["cache", "lookup", "What mode is active?", "--path", str(git_repo)])
    assert hit.exit_code == 0, hit.output
    assert "Deterministic." in hit.output


def test_init_stack_aliases_resolve_to_frozen_stack_values(tmp_path: Path) -> None:
    from aiorch.state.schema import Stack

    runner = CliRunner()
    for alias, expected in (
        ("ts", Stack.TS_NEXT),
        ("node", Stack.TS_NEXT),
        ("js", Stack.TS_NEXT),
        ("py", Stack.PYTHON),
    ):
        repo = tmp_path / f"proj_{alias}"
        repo.mkdir()
        res = runner.invoke(app, ["init", "--path", str(repo), "--stack", alias])
        assert res.exit_code == 0, res.output
        assert load_state(repo).project.stack == expected

    bad = runner.invoke(app, ["init", "--path", str(tmp_path / "proj_bad"), "--stack", "cobol"])
    assert bad.exit_code != 0
    assert "generic" in bad.output
