from __future__ import annotations

import json
import subprocess
from pathlib import Path

import httpx
import pytest

from aiorch.compress.ollama_client import OllamaClient


def run_git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert proc.returncode == 0, f"git {' '.join(args)} failed: {proc.stderr}"
    return proc.stdout


@pytest.fixture()
def git_repo(tmp_path: Path) -> Path:
    """A minimal Python-stack git repository with one commit."""
    repo = tmp_path / "demo"
    repo.mkdir()
    run_git(repo, "init", "-b", "main")
    run_git(repo, "config", "user.email", "test@example.com")
    run_git(repo, "config", "user.name", "Test User")
    (repo / "pyproject.toml").write_text('[project]\nname = "demo"\nversion = "0.0.0"\n', encoding="utf-8")
    (repo / "app.py").write_text("print('hello')\n", encoding="utf-8")
    run_git(repo, "add", ".")
    run_git(repo, "commit", "-m", "initial commit")
    return repo


@pytest.fixture(autouse=True)
def isolated_global_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep tests away from the real ~/.ai-wrap directory."""
    monkeypatch.setenv("AI_WRAP_HOME", str(tmp_path / "global-home"))


# --- Phase 2: offline Ollama mocks (httpx.MockTransport; no server, no network) ---

VALID_DIFF_JSON = json.dumps(
    {
        "intent": "Add Phase 2 compression",
        "files": [{"path": "src/aiorch/cli.py", "change": "wire compress commands"}],
        "risks": [],
        "test_notes": "uv run pytest",
    }
)
VALID_LOG_JSON = json.dumps(
    {
        "severity": "error",
        "root_causes": [{"cause": "Missing dependency 'left-pad'", "evidence": "ModuleNotFoundError at line 3"}],
        "fix_options": ["Install left-pad and re-run tests"],
    }
)


def ndjson(chunks: list[str]) -> bytes:
    """Ollama-style streaming response: content chunks + final stats chunk."""
    lines = [json.dumps({"message": {"role": "assistant", "content": c}, "done": False}) for c in chunks]
    lines.append(
        json.dumps(
            {
                "message": {"role": "assistant", "content": ""},
                "done": True,
                "prompt_eval_count": 100,
                "eval_count": 42,
                "load_duration": 1_000_000,
            }
        )
    )
    return ("\n".join(lines) + "\n").encode()


def mock_ollama_client(content: str | list[str] = VALID_DIFF_JSON) -> OllamaClient:
    """Client wired to MockTransport: /api/tags + /api/chat, fully offline."""
    chunks = [content] if isinstance(content, str) else content

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "llama3.2:latest"}]})
        return httpx.Response(200, content=ndjson(chunks), headers={"Content-Type": "application/x-ndjson"})

    return OllamaClient(transport=httpx.MockTransport(handler))

