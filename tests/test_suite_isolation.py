"""The test suite runs against a private home, git config and working directory, never the developer's.

The probe tests check the isolation from inside a normal run. The replay tests start a nested pytest run
of the probes with an unusual host environment (git hook variables, a customised global git config, provider
keys, a repository above the temp directory, an ai-wrap checkout as the start directory) and check that the
nested run passes and that nothing outside its temp directory changed.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import run_git

_REPO_ROOT = Path(__file__).resolve().parents[1]
_THIS_FILE = Path(__file__).resolve()
_TEST_IDENTITY = "Test User <test@example.com>"
_ALLOWED_GIT_VARS = {
    "GIT_CONFIG_GLOBAL",
    "GIT_CONFIG_NOSYSTEM",
    "GIT_ATTR_NOSYSTEM",
    "GIT_CEILING_DIRECTORIES",
    "GIT_TERMINAL_PROMPT",
    "GIT_EDITOR",
}
# Mirrors ISOLATED_GITCONFIG in tests/conftest.py.
_ISOLATED_GLOBAL_KEYS = {
    "user.name",
    "user.email",
    "init.defaultbranch",
    "maintenance.auto",
    "core.longpaths",
    "safe.directory",
}


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=120,
    )


def _git_version() -> tuple[int, ...]:
    out = _git(Path.cwd(), "version").stdout
    match = re.search(r"(\d+)\.(\d+)", out)
    return (int(match.group(1)), int(match.group(2))) if match else (0, 0)


# --------------------------------------------------------------------------- probes (run in every suite run)


def test_probe_process_state_is_isolated(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    basetemp = tmp_path_factory.getbasetemp().resolve()
    assert Path.cwd().resolve() == tmp_path.resolve()
    assert Path.home().resolve().is_relative_to(basetemp)
    for name in ("HOME", "USERPROFILE", "XDG_CONFIG_HOME", *(("APPDATA",) if os.name == "nt" else ())):
        assert Path(os.environ[name]).resolve().is_relative_to(basetemp), name
    leaked = sorted(
        name
        for name in os.environ
        if name.upper().endswith("_API_KEY")
        or name.upper() in {"CODEX_HOME", "OLLAMA_HOST"}
        or (name.upper().startswith("AI_WRAP_") and name.upper() != "AI_WRAP_HOME")
    )
    assert leaked == []
    assert {name.upper() for name in os.environ if name.upper().startswith("GIT_")} <= _ALLOWED_GIT_VARS


def test_probe_git_reads_no_host_config(git_repo: Path) -> None:
    if _git_version() < (2, 26):
        pytest.skip("git >= 2.26 is needed for --show-scope")
    scopes: dict[str, set[str]] = {}
    for line in run_git(git_repo, "config", "--list", "--show-scope").splitlines():
        scope, _, entry = line.partition("\t")
        scopes.setdefault(scope, set()).add(entry.partition("=")[0].lower())
    assert set(scopes) <= {"global", "local"}, scopes
    assert scopes.get("global", set()) == _ISOLATED_GLOBAL_KEYS


def test_probe_new_repositories_use_the_test_identity(tmp_path: Path) -> None:
    repo = tmp_path / "fresh"
    repo.mkdir()
    run_git(repo, "init")
    (repo / "mod.py").write_text("value = 1\n", encoding="utf-8")
    run_git(repo, "add", ".")
    run_git(repo, "commit", "-m", "first")
    assert run_git(repo, "log", "-1", "--format=%an <%ae>|%cn <%ce>").strip() == f"{_TEST_IDENTITY}|{_TEST_IDENTITY}"
    assert run_git(repo, "symbolic-ref", "--short", "HEAD").strip() == "main"
    assert run_git(repo, "ls-files").split() == ["mod.py"]
    assert re.fullmatch(r"[0-9a-f]{40}", run_git(repo, "rev-parse", "HEAD").strip())
    assert run_git(repo, "var", "GIT_EDITOR").strip() == ":"


def test_probe_git_identity_survives_a_test_that_moves_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if _git_version() < (2, 32):
        pytest.skip("git >= 2.32 is needed for GIT_CONFIG_GLOBAL")
    other_home = tmp_path / "other-home"
    other_home.mkdir()
    monkeypatch.setenv("HOME", str(other_home))
    monkeypatch.setenv("USERPROFILE", str(other_home))
    repo = tmp_path / "moved"
    repo.mkdir()
    run_git(repo, "init")
    run_git(repo, "commit", "--allow-empty", "-m", "first")
    assert run_git(repo, "log", "-1", "--format=%an <%ae>").strip() == _TEST_IDENTITY


def test_probe_git_never_discovers_a_repository_above_the_temp_root(tmp_path: Path) -> None:
    probe = _git(tmp_path, "rev-parse", "--absolute-git-dir")
    assert probe.returncode != 0, probe.stdout


def test_probe_fixture_commit_and_hook_install_stay_in_the_fixture(git_repo: Path) -> None:
    from aiorch.state.store import install_post_commit_hook

    (git_repo / "second.py").write_text("value = 2\n", encoding="utf-8")
    run_git(git_repo, "add", "second.py")
    run_git(git_repo, "commit", "-m", "second commit")
    assert Path(run_git(git_repo, "rev-parse", "--show-toplevel").strip()).resolve() == git_repo.resolve()
    assert run_git(git_repo, "log", "--format=%s").splitlines() == ["second commit", "initial commit"]
    assert sorted(run_git(git_repo, "ls-files").split()) == ["app.py", "pyproject.toml", "second.py"]
    installed, hook = install_post_commit_hook(git_repo)
    assert installed and hook.resolve() == (git_repo / ".git" / "hooks" / "post-commit").resolve()


def test_probe_hook_error_log_without_cwd_stays_in_the_test_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from aiorch.hooks import run_hook_cli

    assert Path.cwd().resolve() == tmp_path.resolve()

    def _boom(_payload: dict, *, fmt: str = "auto") -> dict:
        raise RuntimeError("isolation probe")

    monkeypatch.setattr("aiorch.hooks.handle_pre_tool", _boom)
    payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "pytest -q"}}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    assert run_hook_cli(["pre-tool", "--format", "claude"]) == 0
    assert json.loads(capsys.readouterr().out) == {}
    assert not (tmp_path / ".ai-context").exists()


def test_probe_run_git_reports_a_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict = {}

    def _hang(*args, **kwargs):
        seen.update(kwargs)
        raise subprocess.TimeoutExpired(cmd=args[0], timeout=kwargs.get("timeout") or 0)

    monkeypatch.setattr("tests.conftest.subprocess.run", _hang)
    with pytest.raises(pytest.fail.Exception, match="timed out"):
        run_git(tmp_path, "status")
    assert seen.get("timeout")


def test_user_home_fixture_moves_home_and_keeps_git_identity(user_home: Path, tmp_path: Path) -> None:
    assert Path.home().resolve() == user_home.resolve()
    names = ("HOME", "USERPROFILE", "XDG_CONFIG_HOME", *(("APPDATA",) if os.name == "nt" else ()))
    for name in names:
        assert Path(os.environ[name]).resolve().is_relative_to(user_home.resolve()), name
    if _git_version() < (2, 32):
        return
    repo = tmp_path / "in-user-home"
    repo.mkdir()
    run_git(repo, "init")
    run_git(repo, "commit", "--allow-empty", "-m", "first")
    assert run_git(repo, "log", "-1", "--format=%an <%ae>").strip() == _TEST_IDENTITY


def test_shared_home_check_reports_and_restores(tmp_path: Path) -> None:
    from tests.conftest import ISOLATED_GITCONFIG, check_shared_home

    home = tmp_path / "shared-home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / "settings.json").write_text("{}", encoding="utf-8")
    (home / ".gitconfig").write_text("[user]\n\tname = Changed\n", encoding="utf-8")
    with pytest.raises(pytest.fail.Exception, match=r"\.claude"):
        check_shared_home(home)
    assert [p.name for p in home.iterdir()] == [".gitconfig"]
    assert (home / ".gitconfig").read_text(encoding="utf-8") == ISOLATED_GITCONFIG
    check_shared_home(home)  # clean now: no failure


# --------------------------------------------------------------------------- replays (nested pytest runs)


def _node(test_file: Path, name: str) -> str:
    return f"{test_file}::{name}"


_PROBES = {
    "state": _node(_THIS_FILE, "test_probe_process_state_is_isolated"),
    "config": _node(_THIS_FILE, "test_probe_git_reads_no_host_config"),
    "identity": _node(_THIS_FILE, "test_probe_new_repositories_use_the_test_identity"),
    "moved_home": _node(_THIS_FILE, "test_probe_git_identity_survives_a_test_that_moves_home"),
    "ceiling": _node(_THIS_FILE, "test_probe_git_never_discovers_a_repository_above_the_temp_root"),
    "fixture": _node(_THIS_FILE, "test_probe_fixture_commit_and_hook_install_stay_in_the_fixture"),
    "hook_log": _node(_THIS_FILE, "test_probe_hook_error_log_without_cwd_stays_in_the_test_directory"),
}


def _run_nested_pytest(
    nodes: list[str], *, cwd: Path, basetemp: Path, env: dict[str, str], extra: tuple[str, ...] = ()
) -> subprocess.CompletedProcess[str]:
    full_env = dict(os.environ)
    full_env.pop("PYTEST_ADDOPTS", None)
    full_env.update(env)
    cmd = [
        sys.executable,
        "-m",
        "pytest",
        "-p",
        "no:cacheprovider",
        "-c",
        str(_REPO_ROOT / "pyproject.toml"),
        "--rootdir",
        str(_REPO_ROOT),
        f"--basetemp={basetemp}",
        *extra,
        *nodes,
    ]
    return subprocess.run(
        cmd,
        cwd=cwd,
        env=full_env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=600,
    )


def _snapshot(root: Path, *, skip: Path | None = None) -> dict[str, str]:
    digest: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if skip is not None and (path == skip or skip in path.parents):
            continue
        rel = path.relative_to(root).as_posix()
        digest[rel] = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "dir"
    return digest


def _outer_repo(parent: Path, name: str = "outer") -> Path:
    repo = parent / name
    repo.mkdir()
    run_git(repo, "init", "-b", "main")
    (repo / "keep.txt").write_text("keep\n", encoding="utf-8")
    run_git(repo, "add", "keep.txt")
    run_git(repo, "commit", "-m", "outer base")
    return repo


def _failure_report(proc: subprocess.CompletedProcess[str]) -> str:
    return f"nested pytest exited {proc.returncode}\n{proc.stdout[-6000:]}\n{proc.stderr[-3000:]}"


def _write_hook(path: Path, marker: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(f'#!/bin/sh\necho "{path.name}" >> "{marker.as_posix()}"\nexit 0\n')
    path.chmod(0o755)


def test_replay_suite_started_by_a_hook_in_a_linked_worktree(tmp_path: Path) -> None:
    """A pre-commit hook in a linked worktree exports GIT_DIR and an absolute GIT_INDEX_FILE and starts
    pytest in the worktree, which is an ai-wrap checkout with a tracked .ai-context/."""
    from aiorch.state.store import init_context

    host = tmp_path / "host"
    host.mkdir()
    checkout = _outer_repo(host, "checkout")
    init_context(checkout, name="checkout")
    run_git(checkout, "add", ".ai-context")
    run_git(checkout, "commit", "-m", "track context")
    worktree = host / "checkout-wt"
    run_git(checkout, "worktree", "add", "-b", "feature", str(worktree))
    admin = checkout / ".git" / "worktrees" / worktree.name
    hooks_tests = _REPO_ROOT / "tests" / "test_hooks.py"
    before = _snapshot(host)
    proc = _run_nested_pytest(
        [
            *(_PROBES[key] for key in ("state", "identity", "fixture", "hook_log")),
            _node(hooks_tests, "test_entrypoint_hook_event_fast_path_skips_heavy_imports"),
            _node(hooks_tests, "test_pre_tool_cli_entrypoint_handles_stdin_and_fails_open"),
        ],
        cwd=worktree,
        basetemp=tmp_path / "nested",
        env={"GIT_DIR": str(admin), "GIT_INDEX_FILE": str(admin / "index")},
        extra=("-s",),
    )
    assert proc.returncode == 0, _failure_report(proc)
    assert not (worktree / ".ai-context" / "local" / "logs" / "hooks.log").exists()
    assert not (worktree / ".ai-context" / "local" / "last_hook.json").exists()
    assert _snapshot(host) == before


def test_replay_suite_on_a_customised_developer_machine(tmp_path: Path) -> None:
    """Global, XDG, system and command-line git config with hooks, signing, excludes and another identity;
    git repository variables; provider keys; ai-wrap overrides; and a temp directory inside another repo."""
    host = tmp_path / "host"
    marker = tmp_path / "host-hook-ran.txt"
    hooks = host / "hooks"
    for name in ("pre-commit", "commit-msg", "post-commit", "post-checkout"):
        _write_hook(hooks / name, marker)
    template = host / "template"
    _write_hook(template / "hooks" / "post-commit", marker)
    (host / "ignore").write_text("*.py\n", encoding="utf-8")
    custom_config = (
        f"[core]\n\thooksPath = {hooks.as_posix()}\n\texcludesFile = {(host / 'ignore').as_posix()}\n"
        f"[commit]\n\tgpgsign = true\n[gpg]\n\tprogram = {(host / 'no-such-gpg').as_posix()}\n"
        "[user]\n\tname = Host User\n\temail = host@example.invalid\n"
        f"[init]\n\ttemplateDir = {template.as_posix()}\n\tdefaultBranch = host-branch\n"
    )
    home = host / "home"
    home.mkdir()
    (home / ".gitconfig").write_text(custom_config, encoding="utf-8")
    xdg_git = host / "xdg" / "git"
    xdg_git.mkdir(parents=True)
    (xdg_git / "config").write_text(custom_config, encoding="utf-8")
    (xdg_git / "ignore").write_text("*.py\n", encoding="utf-8")
    (host / "global.gitconfig").write_text(custom_config, encoding="utf-8")
    (host / "system.gitconfig").write_text(custom_config, encoding="utf-8")
    outer = _outer_repo(host)
    host_env = {
        "HOME": str(home),
        "USERPROFILE": str(home),
        "XDG_CONFIG_HOME": str(host / "xdg"),
        "APPDATA": str(home / "AppData" / "Roaming"),
        "CODEX_HOME": str(host / "codex"),
        "GIT_WORK_TREE": str(outer),
        "GIT_OBJECT_DIRECTORY": str(outer / ".git" / "objects"),
        "GIT_COMMON_DIR": str(outer / ".git"),
        "GIT_CONFIG_GLOBAL": str(host / "global.gitconfig"),
        "GIT_CONFIG_SYSTEM": str(host / "system.gitconfig"),
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "core.hooksPath",
        "GIT_CONFIG_VALUE_0": hooks.as_posix(),
        "GIT_CONFIG_PARAMETERS": "'user.email'='host@example.invalid'",
        "GIT_TEMPLATE_DIR": str(template),
        "GIT_DEFAULT_HASH": "sha256",
        "EDITOR": "host-editor",
        "VISUAL": "host-editor",
        "ANTHROPIC_API_KEY": "sentinel-not-a-key",
        "GEMINI_API_KEY": "sentinel-not-a-key",
        "OPENAI_API_KEY": "sentinel-not-a-key",
        "AI_WRAP_APP_HTML": str(host / "app.html"),
        "AI_WRAP_NO_TELEMETRY": "1",
        "OLLAMA_HOST": "http://127.0.0.1:9",
    }
    nested_basetemp = outer / "pytest-temp"
    before = _snapshot(host)
    proc = _run_nested_pytest(
        [_PROBES[key] for key in ("state", "config", "identity", "moved_home", "ceiling", "fixture")],
        cwd=outer,
        basetemp=nested_basetemp,
        env=host_env,
    )
    assert proc.returncode == 0, _failure_report(proc)
    assert not marker.exists(), marker.read_text(encoding="utf-8")
    assert _snapshot(host, skip=nested_basetemp) == before
