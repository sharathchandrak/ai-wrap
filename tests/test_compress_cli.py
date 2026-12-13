from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from aiorch.cli import app
from aiorch.compress.ollama_client import OllamaClient
from aiorch.state.store import load_state
from aiorch.telemetry.db import roi_summary
from tests.conftest import (
    VALID_DIFF_JSON,
    VALID_LOG_JSON,
    make_large_failing_log,
    mock_ollama_client,
    ndjson,
    run_git,
    write_large_change,
)

runner = CliRunner()


def _init(repo: Path) -> None:
    assert runner.invoke(app, ["init", "--path", str(repo)]).exit_code == 0


def _make_change(repo: Path) -> None:
    write_large_change(repo)  # >600 tokens: above min_llm_tokens so the LLM overlay path is exercised


def _never_called() -> object:
    raise AssertionError("Ollama client must not be created on this path")


def _captures(repo: Path) -> list[Path]:
    cap = repo / ".ai-context" / "local" / "logs" / "captures"
    return sorted(cap.glob("*.log")) if cap.is_dir() else []


@pytest.fixture()
def diff_client(monkeypatch: pytest.MonkeyPatch) -> OllamaClient:
    client = mock_ollama_client()
    monkeypatch.setattr("aiorch.compress.diff_compressor.make_client", lambda: client)
    return client


def test_compress_diff_success_and_roi(git_repo: Path, diff_client: OllamaClient) -> None:
    _init(git_repo)
    _make_change(git_repo)
    result = runner.invoke(app, ["compress", "diff", "--path", str(git_repo)])
    assert result.exit_code == 0, result.output
    assert "Add Phase 2 compression" in result.output
    assert "Changed files (1)" in result.output  # deterministic skeleton is always present
    assert "hybrid |" in result.output and "attempts 1" in result.output
    result.output.encode("cp1252")  # regression: legacy Windows console must not crash
    roi = roi_summary(git_repo)
    assert roi is not None and "1 run(s)" in roi

    status = runner.invoke(app, ["status", "--path", str(git_repo)])
    assert "Local compression" in status.output
    assert len(_captures(git_repo)) == 1  # one scrubbed diff capture


def test_compress_diff_clean_tree_fails_cleanly(git_repo: Path, diff_client: OllamaClient) -> None:
    _init(git_repo)
    result = runner.invoke(app, ["compress", "diff", "--path", str(git_repo)])
    assert result.exit_code == 1
    assert "No diff to compress" in result.output
    assert "Traceback" not in result.output


def test_compress_diff_offline_falls_back_to_skeleton(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    monkeypatch.setattr(
        "aiorch.compress.diff_compressor.make_client",
        lambda: OllamaClient(transport=httpx.MockTransport(handler)),
    )
    _init(git_repo)
    _make_change(git_repo)
    result = runner.invoke(app, ["compress", "diff", "--path", str(git_repo)])
    assert result.exit_code == 0, result.output
    assert "Changed files (1)" in result.output
    assert (
        "local LLM unavailable" in result.output
        and "Raw scrubbed diff: .ai-context/local/logs/captures/" in result.output
    )
    assert "Traceback" not in result.output
    roi = roi_summary(git_repo)
    assert roi is not None and "1 run(s)" in roi  # deterministic fallback is a successful, token-saving run


def test_compress_diff_deterministic_flag_never_touches_ollama(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("aiorch.compress.diff_compressor.make_client", _never_called)
    _init(git_repo)
    _make_change(git_repo)
    result = runner.invoke(app, ["compress", "diff", "--path", str(git_repo), "--deterministic"])
    assert result.exit_code == 0, result.output
    assert "deterministic | in~" in result.output and "attempts" not in result.output
    assert "Local LLM overlay" not in result.output


def test_compress_diff_small_input_bypasses_llm(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("aiorch.compress.diff_compressor.make_client", _never_called)
    _init(git_repo)
    (git_repo / "app.py").write_text("print('tiny change')\n", encoding="utf-8")
    result = runner.invoke(app, ["compress", "diff", "--path", str(git_repo)])
    assert result.exit_code == 0, result.output
    assert "Changed files (1)" in result.output and "Local LLM overlay" not in result.output


def test_compress_diff_fidelity_failure_falls_back_to_skeleton(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hallucinated = json.dumps(
        {"intent": "x", "files": [{"path": "ghost/missing.py", "change": "c"}], "risks": [], "test_notes": ""}
    )
    monkeypatch.setattr("aiorch.compress.diff_compressor.make_client", lambda: mock_ollama_client(hallucinated))
    _init(git_repo)
    _make_change(git_repo)
    result = runner.invoke(app, ["compress", "diff", "--path", str(git_repo)])
    assert result.exit_code == 0, result.output
    assert "overlay discarded (hallucinated_path: ghost/missing.py)" in result.output
    assert "Local LLM overlay" not in result.output and "deterministic_fallback" in result.output


def test_compress_log_success(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("aiorch.compress.log_compressor.make_client", lambda: mock_ollama_client(VALID_LOG_JSON))
    _init(git_repo)
    log = git_repo / "build.log"
    log.write_text(make_large_failing_log(), encoding="utf-8")
    result = runner.invoke(app, ["compress", "log", str(log), "--path", str(git_repo)])
    assert result.exit_code == 0, result.output
    assert "Missing dependency 'left-pad'" in result.output
    assert "Fix options" in result.output
    assert "ModuleNotFoundError: No module named" in result.output  # deterministic skeleton cluster
    assert "[lines " in result.output and "Rich" not in result.output  # bracket labels print literally
    assert len(_captures(git_repo)) == 1


def test_compress_log_offline_and_deterministic_emit_skeleton(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _init(git_repo)
    log = git_repo / "build.log"
    log.write_text(make_large_failing_log(), encoding="utf-8")

    monkeypatch.setattr("aiorch.compress.log_compressor.make_client", _never_called)
    det = runner.invoke(app, ["compress", "log", str(log), "--path", str(git_repo), "--deterministic"])
    assert det.exit_code == 0, det.output
    assert "ModuleNotFoundError" in det.output and "Local LLM overlay" not in det.output

    from aiorch.compress.ollama_client import OllamaOfflineError

    def offline() -> object:
        raise OllamaOfflineError("Ollama is not running")

    monkeypatch.setattr("aiorch.compress.log_compressor.make_client", offline)
    off = runner.invoke(app, ["compress", "log", str(log), "--path", str(git_repo)])
    assert off.exit_code == 0, off.output
    assert "local LLM unavailable" in off.output and "Raw scrubbed log:" in off.output


def test_compress_log_empty_and_ansi_only_input_fail_cleanly(git_repo: Path) -> None:
    _init(git_repo)
    log = git_repo / "empty.log"
    log.write_text("\x1b[31m\x1b[0m  \n", encoding="utf-8")
    result = runner.invoke(app, ["compress", "log", str(log), "--path", str(git_repo)])
    assert result.exit_code == 1 and "Empty log input" in result.output


def test_compress_log_tiny_input_skips_capture_footer(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("aiorch.compress.log_compressor.make_client", _never_called)
    _init(git_repo)
    log = git_repo / "tiny.log"
    log.write_text("src/app.ts(1,2): error TS2322: bad\n", encoding="utf-8")
    result = runner.invoke(app, ["compress", "log", str(log), "--path", str(git_repo), "--deterministic"])
    assert result.exit_code == 0, result.output
    assert "TS2322" in result.output
    assert "Raw scrubbed log:" not in result.output
    assert _captures(git_repo) == []


def test_handoff_generate_preserves_human_fields(git_repo: Path, diff_client: OllamaClient) -> None:
    _init(git_repo)
    assert (
        runner.invoke(app, ["handoff", "update", "--path", str(git_repo), "--yes", "-o", "Human objective"]).exit_code
        == 0
    )
    _make_change(git_repo)
    result = runner.invoke(app, ["handoff", "generate", "--path", str(git_repo), "--yes"])
    assert result.exit_code == 0, result.output

    state = load_state(git_repo)
    assert state.current_objective == "Human objective"  # untouched
    assert "Add Phase 2 compression" in state.ai_brief
    handoff = (git_repo / ".ai-context" / "HANDOFF.md").read_text(encoding="utf-8")
    assert "## AI Diff Brief (auto)" in handoff
    assert "Human objective" in handoff
    assert _captures(git_repo) == []  # handoff generate never leaves orphaned captures


def test_handoff_generate_deterministic_stores_compact_brief(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("aiorch.compress.diff_compressor.make_client", _never_called)
    _init(git_repo)
    _make_change(git_repo)
    result = runner.invoke(app, ["handoff", "generate", "--path", str(git_repo), "--yes", "--deterministic"])
    assert result.exit_code == 0, result.output
    brief = load_state(git_repo).ai_brief
    assert brief.startswith("Changed files (1)") and "app.py" in brief and len(brief) <= 2400
    assert _captures(git_repo) == []


def test_hook_install_and_remove(git_repo: Path) -> None:
    hook = git_repo / ".git" / "hooks" / "post-commit"
    result = runner.invoke(app, ["hook", "install", "--path", str(git_repo)])
    assert result.exit_code == 0, result.output
    assert hook.exists()
    assert "ai-wrap-post-commit-reminder" in hook.read_text(encoding="utf-8")

    # Foreign hooks are never overwritten.
    hook.write_text("#!/bin/sh\necho custom\n", encoding="utf-8")
    result = runner.invoke(app, ["hook", "install", "--path", str(git_repo)])
    assert "left untouched" in result.output
    assert hook.read_text(encoding="utf-8") == "#!/bin/sh\necho custom\n"

    result = runner.invoke(app, ["hook", "remove", "--path", str(git_repo)])
    assert "Nothing to remove" in result.output  # foreign hook is not ours to delete
    assert hook.exists()


def test_prompt_contains_complete_filtered_file_list(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Even when patches are truncated, the complete post-exclusion file list (minus secrets) reaches the model."""
    captured: dict = {}
    reply = '{"intent":"x","files":[{"path":"app.py","change":"c"}],"risks":[],"test_notes":""}'

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "llama3.2:latest"}]})
        payload = json.loads(request.content)
        captured["user"] = payload["messages"][1]["content"]
        return httpx.Response(200, content=ndjson([reply]))

    monkeypatch.setattr(
        "aiorch.compress.diff_compressor.make_client",
        lambda: OllamaClient(transport=httpx.MockTransport(handler)),
    )
    _init(git_repo)
    _make_change(git_repo)
    (git_repo / ".env.local").write_text("API_KEY=supersecretvalue1234\n", encoding="utf-8")
    run_git(git_repo, "add", "-f", ".env.local")
    result = runner.invoke(app, ["compress", "diff", "--path", str(git_repo)])
    assert result.exit_code == 0, result.output
    assert "COMPLETE FILE LIST" in captured["user"]
    assert "- app.py (+" in captured["user"]
    assert "1 file changed" not in captured["user"]  # git --stat is no longer sent
    assert ".env.local" not in captured["user"] and "supersecretvalue1234" not in captured["user"]


def test_ref_flag_injection_rejected_and_zero_commit_repo(tmp_path: Path, diff_client: OllamaClient) -> None:
    # Reject --ref starting with '-'
    empty_repo = tmp_path / "fresh"
    empty_repo.mkdir()
    run_git(empty_repo, "init", "-b", "main")
    run_git(empty_repo, "config", "user.email", "test@example.com")
    run_git(empty_repo, "config", "user.name", "Test User")
    write_large_change(empty_repo)
    run_git(empty_repo, "add", "app.py")

    bad = runner.invoke(app, ["compress", "diff", "--path", str(empty_repo), "--ref", "--output=evil"])
    assert bad.exit_code == 1
    assert "Invalid git ref" in bad.output

    # Zero-commit repo with staged file compresses cleanly without failing on HEAD
    ok = runner.invoke(app, ["compress", "diff", "--path", str(empty_repo)])
    assert ok.exit_code == 0, ok.output
    assert "Add Phase 2 compression" in ok.output


def test_valid_diff_json_is_grounded_in_the_fixture_repo() -> None:
    assert json.loads(VALID_DIFF_JSON)["files"][0]["path"] == "app.py"
