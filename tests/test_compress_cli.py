from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from aiorch.cli import app
from aiorch.compress.ollama_client import OllamaClient
from aiorch.state.store import load_state
from aiorch.telemetry.db import roi_summary
from tests.conftest import VALID_LOG_JSON, mock_ollama_client

runner = CliRunner()


def _init(repo: Path) -> None:
    assert runner.invoke(app, ["init", "--path", str(repo)]).exit_code == 0


def _make_change(repo: Path) -> None:
    (repo / "app.py").write_text("print('phase 2 change')\n", encoding="utf-8")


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
    assert "attempts 1" in result.output
    result.output.encode("cp1252")  # regression: legacy Windows console must not crash
    roi = roi_summary(git_repo)
    assert roi is not None and "1 run(s)" in roi

    status = runner.invoke(app, ["status", "--path", str(git_repo)])
    assert "Local compression" in status.output


def test_compress_diff_clean_tree_fails_cleanly(git_repo: Path, diff_client: OllamaClient) -> None:
    _init(git_repo)
    result = runner.invoke(app, ["compress", "diff", "--path", str(git_repo)])
    assert result.exit_code == 1
    assert "No diff to compress" in result.output
    assert "Traceback" not in result.output


def test_compress_diff_offline_is_clean_error(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    monkeypatch.setattr(
        "aiorch.compress.diff_compressor.make_client",
        lambda: OllamaClient(transport=httpx.MockTransport(handler)),
    )
    _init(git_repo)
    _make_change(git_repo)
    result = runner.invoke(app, ["compress", "diff", "--path", str(git_repo)])
    assert result.exit_code == 1
    assert "Ollama problem" in result.output
    assert "Traceback" not in result.output
    assert roi_summary(git_repo) is None  # error run recorded, but not counted as success


def test_compress_log_success(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("aiorch.compress.log_compressor.make_client", lambda: mock_ollama_client(VALID_LOG_JSON))
    _init(git_repo)
    log = git_repo / "build.log"
    log.write_text("Traceback ...\nModuleNotFoundError: No module named 'left-pad'\n", encoding="utf-8")
    result = runner.invoke(app, ["compress", "log", str(log), "--path", str(git_repo)])
    assert result.exit_code == 0, result.output
    assert "Missing dependency 'left-pad'" in result.output
    assert "Fix options" in result.output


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


def test_prompt_contains_complete_stat_file_list(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """M3.0: even when patches are truncated, the full --stat list reaches the model."""
    import json

    from tests.conftest import ndjson

    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "llama3.2:latest"}]})
        payload = json.loads(request.content)
        captured["user"] = payload["messages"][1]["content"]
        return httpx.Response(200, content=ndjson(['{"intent":"x","files":[],"risks":[],"test_notes":""}']))

    monkeypatch.setattr(
        "aiorch.compress.diff_compressor.make_client",
        lambda: OllamaClient(transport=httpx.MockTransport(handler)),
    )
    _init(git_repo)
    _make_change(git_repo)
    result = runner.invoke(app, ["compress", "diff", "--path", str(git_repo)])
    assert result.exit_code == 0, result.output
    assert "COMPLETE FILE LIST" in captured["user"]
    assert "app.py" in captured["user"]  # stat line present
    assert "1 file changed" in captured["user"]


def test_ref_flag_injection_rejected_and_zero_commit_repo(tmp_path: Path, diff_client: OllamaClient) -> None:
    from tests.conftest import run_git

    # Reject --ref starting with '-'
    empty_repo = tmp_path / "fresh"
    empty_repo.mkdir()
    run_git(empty_repo, "init", "-b", "main")
    run_git(empty_repo, "config", "user.email", "test@example.com")
    run_git(empty_repo, "config", "user.name", "Test User")
    (empty_repo / "app.py").write_text("print('unborn head')\n", encoding="utf-8")
    run_git(empty_repo, "add", "app.py")

    bad = runner.invoke(app, ["compress", "diff", "--path", str(empty_repo), "--ref", "--output=evil"])
    assert bad.exit_code == 1
    assert "Invalid git ref" in bad.output

    # Zero-commit repo with staged file compresses cleanly without failing on HEAD
    ok = runner.invoke(app, ["compress", "diff", "--path", str(empty_repo)])
    assert ok.exit_code == 0, ok.output
    assert "Add Phase 2 compression" in ok.output
