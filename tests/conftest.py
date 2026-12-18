from __future__ import annotations

import json
import os
import shutil
import site
import subprocess
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from aiorch.compress.ollama_client import OllamaClient

GIT_TIMEOUT_SECONDS = 120

# The only git config tests see besides each repository's own .git/config. It replaces the developer's global
# config and, with GIT_CONFIG_NOSYSTEM, the system config (Git for Windows' core.autocrlf=true included), so every
# OS sees git's defaults. No core.hooksPath on purpose: `ai-wrap hook install` follows it and tests expect .git/hooks.
#   maintenance.auto=false  no background `git maintenance` after each commit (faster; no process holding temp files)
#   core.longpaths=true     Git for Windows in deep temp paths
#   safe.directory=*        temp dirs on shares, FAT/exFAT or owned by another account
ISOLATED_GITCONFIG = """\
[user]
\tname = Test User
\temail = test@example.com
[init]
\tdefaultBranch = main
[maintenance]
\tauto = false
[core]
\tlongpaths = true
[safe]
\tdirectory = *
"""

# Host variables that would point tests at the developer's repositories, config, data or services.
_HOST_PREFIXES = ("GIT_", "AI_WRAP_")
_HOST_SUFFIXES = ("_API_KEY",)
_HOST_NAMES = frozenset({"OLLAMA_HOST", "CODEX_HOME"})


def _is_host_variable(name: str) -> bool:
    upper = name.upper()
    return upper.startswith(_HOST_PREFIXES) or upper.endswith(_HOST_SUFFIXES) or upper in _HOST_NAMES


def _point_home_at(mp: pytest.MonkeyPatch, home: Path) -> None:
    mp.setenv("HOME", str(home))  # POSIX Path.home(), git on every OS (older git finds .gitconfig here)
    mp.setenv("USERPROFILE", str(home))  # Path.home() on Windows
    mp.setenv("XDG_CONFIG_HOME", str(home / ".config"))  # git's default global excludes/attributes paths
    if os.name == "nt":
        mp.setenv("APPDATA", str(home / "AppData" / "Roaming"))


def run_git(repo: Path, *args: str) -> str:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=GIT_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        pytest.fail(f"git {' '.join(args)} timed out after {GIT_TIMEOUT_SECONDS}s (waiting for a prompt or a hook?)")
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


def check_shared_home(home: Path) -> None:
    """Fail the current test if it changed the shared test home, after restoring it.

    Uses os-level calls so a test that patched pathlib cannot break the check.
    """
    stray = sorted(name for name in os.listdir(home) if name != ".gitconfig")
    gitconfig = os.path.join(home, ".gitconfig")
    try:
        with open(gitconfig, encoding="utf-8") as fh:
            changed = fh.read() != ISOLATED_GITCONFIG
    except OSError:
        changed = True
    if not stray and not changed:
        return
    for name in stray:
        target = os.path.join(home, name)
        if os.path.isdir(target) and not os.path.islink(target):
            shutil.rmtree(target, ignore_errors=True)
        else:
            os.remove(target)
    with open(gitconfig, "w", encoding="utf-8") as fh:
        fh.write(ISOLATED_GITCONFIG)
    what = ", ".join(stray) if stray else ".gitconfig"
    pytest.fail(f"this test changed the shared test home ({what}); request the user_home fixture to get a private one")


@pytest.fixture(scope="session", autouse=True)
def isolated_host_environment(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """Run every test against a private home and git config instead of the developer's.

    Drops inherited GIT_* variables (a git hook or a linked worktree exports GIT_DIR and GIT_INDEX_FILE), ai-wrap
    overrides, provider API keys, OLLAMA_HOST and CODEX_HOME; points the home directory at an empty folder; gives git
    one known config; and stops git from discovering a repository above pytest's temp root.
    """
    home = tmp_path_factory.mktemp("isolated-home")
    (home / ".gitconfig").write_text(ISOLATED_GITCONFIG, encoding="utf-8")
    user_base = os.environ.get("PYTHONUSERBASE") or site.getuserbase()  # keep non-venv user site-packages working
    with pytest.MonkeyPatch.context() as mp:
        for name in [n for n in os.environ if _is_host_variable(n)]:
            mp.delenv(name, raising=False)
        mp.setenv("GIT_CONFIG_GLOBAL", str(home / ".gitconfig"))  # git >= 2.32; older git reads $HOME/.gitconfig
        mp.setenv("GIT_CONFIG_NOSYSTEM", "1")
        mp.setenv("GIT_ATTR_NOSYSTEM", "1")
        mp.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path_factory.getbasetemp()))
        mp.setenv("GIT_TERMINAL_PROMPT", "0")
        mp.setenv("GIT_EDITOR", ":")  # a stray editor launch ends at once instead of waiting
        _point_home_at(mp, home)
        mp.setenv("PYTHONUSERBASE", user_base)
        yield home


@pytest.fixture(autouse=True)
def isolated_global_home(tmp_path: Path, isolated_host_environment: Path) -> Iterator[None]:
    """Keep tests away from the real ~/.ai-wrap directory and from the directory pytest was started in.

    Uses its own MonkeyPatch, so a test's ``monkeypatch.undo()`` cannot drop it, and the shared-home check runs
    after the test's own patches are undone.
    """
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("AI_WRAP_HOME", str(tmp_path / "global-home"))
        mp.delenv("OLLAMA_HOST", raising=False)
        mp.delenv("AI_WRAP_NO_TELEMETRY", raising=False)
        mp.chdir(tmp_path)
        yield
    check_shared_home(isolated_host_environment)


@pytest.fixture()
def user_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A private home directory for a test that writes under ~ (IDE configs, ~/.codex, ...)."""
    home = tmp_path / "user-home"
    home.mkdir()
    _point_home_at(monkeypatch, home)
    return home


# --- Phase 2: offline Ollama mocks (httpx.MockTransport; no server, no network) ---

VALID_DIFF_JSON = json.dumps(
    {
        "intent": "Add Phase 2 compression",
        "files": [{"path": "app.py", "change": "wire compress commands"}],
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


def make_large_diff_body(lines: int = 160) -> str:
    """>600-token Python source body: big enough that the hybrid (LLM overlay) path is exercised."""
    return "".join(f"def handler_{i}(value):\n    return value * {i} + 1  # compute step {i}\n" for i in range(lines))


def write_large_change(repo: Path, name: str = "app.py") -> None:
    (repo / name).write_text(make_large_diff_body(), encoding="utf-8")


def make_large_failing_log(filler: int = 220) -> str:
    """>600-token failing log: passing-test filler followed by a traceback cluster (the failure lives at the end)."""
    lines = [f"tests/test_mod_{i}.py::test_case_{i} PASSED [{i % 100}%]" for i in range(filler)]
    lines += [
        "Traceback (most recent call last):",
        '  File "app.py", line 3, in <module>',
        "    import left_pad",
        "ModuleNotFoundError: No module named 'left-pad'",
        "FAILED tests/test_app.py::test_import - ModuleNotFoundError",
    ]
    return "\n".join(lines) + "\n"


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
