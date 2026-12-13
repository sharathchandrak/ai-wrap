"""Tests for pure-stdlib <50ms shell_runner and decoupled captures (v1.1 Cycle 2 Task 1)."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from aiorch.compress.filtering import estimate_tokens
from aiorch.state.store import init_context
from aiorch.telemetry.db import collect_repo_metrics, connect, daily_savings
from tests.conftest import run_git, write_large_change


def _captures(repo: Path) -> list[Path]:
    cap = repo / ".ai-context" / "local" / "logs" / "captures"
    return sorted(cap.glob("*.log")) if cap.is_dir() else []


def _install_fake_pytest(repo: Path, monkeypatch: pytest.MonkeyPatch, body: str) -> None:
    fake_bin = repo / "bin"
    fake_bin.mkdir(exist_ok=True)
    pytest_shim = fake_bin / ("pytest.cmd" if os.name == "nt" else "pytest")
    script = repo / "fake_pytest.py"
    script.write_text(body, encoding="utf-8")
    if os.name == "nt":
        pytest_shim.write_text(f'@echo off\n"{sys.executable}" "{script}" %*\n', encoding="utf-8")
    else:
        pytest_shim.write_text(f'#!/bin/sh\n"{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
        pytest_shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}")


def test_pure_stdlib_imports_exclude_pydantic_and_typer() -> None:
    probe = (
        "import sys; "
        "import aiorch.compress.shell_runner, aiorch.compress.captures, "
        "aiorch.compress.skeleton, aiorch.compress.filtering; "
        "bad = [m for m in ('pydantic', 'typer', 'rich', 'httpx') if m in sys.modules]; "
        "assert not bad, f'unexpected imports: {bad}'"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr

    cli_probe = (
        "import sys; sys.argv = ['ai-wrap', 'run', '--', sys.executable, '-c', \"print('ok')\"]; "
        "import aiorch.entrypoint as ep; "
        "rc = 0\n"
        "try:\n    ep.main()\nexcept SystemExit as exc:\n    rc = exc.code\n"
        "assert rc == 0, rc; "
        "bad = [m for m in ('pydantic', 'typer', 'rich', 'httpx') if m in sys.modules]; "
        "assert not bad, f'unexpected CLI imports: {bad}'"
    )
    cli_proc = subprocess.run(
        [sys.executable, "-c", cli_probe],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert cli_proc.returncode == 0, cli_proc.stderr


def test_rule2_verbatim_passthrough_including_nonzero_exit(git_repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from aiorch.compress.shell_runner import run_shell_cli

    init_context(git_repo)
    script = "import sys; print('short line 1'); print('short line 2'); sys.exit(3)"
    rc = run_shell_cli(["--", sys.executable, "-c", script], cwd=git_repo)

    captured = capsys.readouterr()
    assert rc == 3
    assert "short line 1\nshort line 2" in captured.out
    assert _captures(git_repo) == []
    assert collect_repo_metrics(git_repo)["compression_runs"] == 0
    assert daily_savings(git_repo) == []


def test_rule3_noisy_pass_collapses_writes_capture_and_records_telemetry(
    git_repo: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from aiorch.compress.shell_runner import run_shell_cli

    init_context(git_repo)
    db_file = git_repo / ".ai-context" / "local" / "telemetry.db"
    if db_file.exists():
        db_file.unlink()
    _install_fake_pytest(
        git_repo,
        monkeypatch,
        "for i in range(249):\n"
        "    print(f'tests/test_mod_{i}.py::test_case_{i} PASSED token=sk-secretvalue1234567890')\n"
        "print('250 passed, 1 skipped in 0.80s')\n",
    )

    rc = run_shell_cli(["--", "pytest", "-q"], cwd=git_repo)
    out = capsys.readouterr().out.strip()

    assert rc == 0
    assert estimate_tokens(out) <= 55
    assert "PASS pytest" in out
    assert "250 passed" in out
    assert "Raw scrubbed log:" in out

    caps = _captures(git_repo)
    assert len(caps) == 1
    cap_text = caps[0].read_text(encoding="utf-8")
    assert "sk-secretvalue1234567890" not in cap_text
    assert "[REDACTED]" in cap_text

    metrics = collect_repo_metrics(git_repo)
    assert metrics["compression_runs"] == 1
    assert int(metrics["compression_net_tokens_saved"] or 0) > 0
    days = daily_savings(git_repo)
    assert days and days[0]["compression_tokens"] > 0

    with connect(git_repo) as conn:
        row = conn.execute("SELECT kind, model, status, mode FROM compression_runs").fetchone()
    assert dict(row) == {"kind": "shell", "model": "deterministic", "status": "ok", "mode": "deterministic"}


def test_no_telemetry_falls_back_to_truncate_log_without_writes(
    git_repo: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from aiorch.compress.shell_runner import run_shell_cli

    init_context(git_repo)
    _install_fake_pytest(
        git_repo,
        monkeypatch,
        "for i in range(249):\n"
        "    print(f'tests/test_mod_{i}.py::test_case_{i} PASSED')\n"
        "print('250 passed, 1 skipped in 0.80s')\n",
    )
    monkeypatch.setenv("AI_WRAP_NO_TELEMETRY", "1")

    rc = run_shell_cli(["--", "pytest"], cwd=git_repo)
    out = capsys.readouterr().out

    assert rc == 0
    assert "Raw scrubbed log:" not in out
    assert not out.startswith("PASS pytest")
    assert "tests/test_mod_0.py::test_case_0 PASSED" in out
    assert "250 passed, 1 skipped in 0.80s" in out
    assert _captures(git_repo) == []
    assert collect_repo_metrics(git_repo)["compression_runs"] == 0
    assert daily_savings(git_repo) == []


def test_git_diff_uses_diff_skeleton(git_repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from aiorch.compress.shell_runner import run_shell_cli

    init_context(git_repo)
    write_large_change(git_repo, "app.py")
    run_git(git_repo, "add", "app.py")

    rc = run_shell_cli(["--", "git", "diff", "--cached"], cwd=git_repo)
    out = capsys.readouterr().out

    assert rc == 0
    assert "Changed files (1):" in out
    assert "Hunks:" in out
    assert "Raw scrubbed diff:" in out
    assert len(_captures(git_repo)) == 1


def test_noisy_failure_uses_log_skeleton_with_capture_pointer(
    git_repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from aiorch.compress.shell_runner import run_shell_cli

    init_context(git_repo)
    script = (
        "import sys\n"
        "for i in range(120):\n"
        "    print(f'step {i} ok')\n"
        "print('Traceback (most recent call last):')\n"
        "print('ValueError: bad payload')\n"
        "sys.exit(1)\n"
    )
    rc = run_shell_cli(["--", sys.executable, "-c", script], cwd=git_repo)
    out = capsys.readouterr().out

    assert rc == 1
    assert "ValueError: bad payload" in out
    assert "step 50 ok" not in out
    assert "Raw scrubbed log:" in out
    assert len(_captures(git_repo)) == 1


def test_inner_double_dash_is_preserved(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from aiorch.compress.shell_runner import run_shell_cli

    rc = run_shell_cli(
        ["--", sys.executable, "-c", "import sys; print('ARGS=' + '|'.join(sys.argv[1:]))", "--", "--keep-me"],
        cwd=tmp_path,
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert "ARGS=--|--keep-me" in out


def test_missing_binary_returns_127_and_empty_args_returns_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from aiorch.compress.shell_runner import run_shell_cli

    assert run_shell_cli([], cwd=tmp_path) == 2
    assert run_shell_cli(["--"], cwd=tmp_path) == 2
    capsys.readouterr()

    rc = run_shell_cli(["--", "definitely_not_a_real_binary_ai_wrap_xyz"], cwd=tmp_path)
    assert rc == 127


def test_entrypoint_run_subcommand_subprocess_and_old_schema_fail_open(git_repo: Path) -> None:
    init_context(git_repo)
    db_file = git_repo / ".ai-context" / "local" / "telemetry.db"
    db_file.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE legacy (id INTEGER PRIMARY KEY)")
    conn.execute("PRAGMA user_version = 2;")
    conn.commit()
    conn.close()

    # Large output against old schema v2 DB must still fail open and succeed.
    large_script = "for i in range(100): print(f'line {i}')"
    proc = subprocess.run(
        [sys.executable, "-m", "aiorch.entrypoint", "run", "--", sys.executable, "-c", large_script],
        cwd=git_repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert proc.returncode == 0
    assert "Raw scrubbed log:" in proc.stdout

    # Short pass-through via entrypoint.
    proc_short = subprocess.run(
        [sys.executable, "-m", "aiorch.entrypoint", "run", "--", sys.executable, "-c", "print('hi')"],
        cwd=git_repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert proc_short.returncode == 0
    assert proc_short.stdout.strip() == "hi"


def test_bench_v1_1_script_passes_strict_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    scripts_dir = Path(__file__).resolve().parents[1] / "scripts"
    monkeypatch.syspath_prepend(str(scripts_dir))
    import bench_v1_1  # type: ignore[import-not-found]

    report = bench_v1_1.run_benchmarks(strict=True)
    assert report["healthy"] is True, report["checks"]
    assert all(c["ok"] for c in report["checks"])


@pytest.mark.parametrize(
    ("cmd", "expected_label", "summary_line"),
    [
        (["npm", "run", "typecheck"], "npm run typecheck", "Found 0 errors. Watching for file changes."),
        (["npm", "--workspace", "apps/web", "test"], "npm test", "Test Files  2 passed (2)"),
        (["npm", "-w", "apps/web", "run", "typecheck"], "npm run typecheck", "Found 0 errors."),
        (["pnpm", "--filter", "@mono/web", "test"], "pnpm test", "Test Files  2 passed (2)"),
        (["python", "-m", "unittest", "discover", "-s", "services/api/tests"], "unittest", "Ran 4 tests in 0.002s"),
        (["npx", "vitest", "run"], "npx vitest", "Test Files  4 passed (4)"),
        (["npx", "--no-install", "tsc", "--noEmit"], "npx tsc", "Found 0 errors."),
        (["pnpx", "jest"], "pnpx jest", "Test Suites: 4 passed, 4 total"),
        (["jest"], "jest", "Test Suites: 4 passed, 4 total"),
        (["mypy", "src/"], "mypy", "Success: no issues found in 12 source files"),
        (["pyright"], "pyright", "0 errors, 0 warnings, 0 informations"),
        (["cargo", "clippy"], "cargo clippy", "Finished `dev` profile [unoptimized + debuginfo] target(s) in 1.2s"),
        (["go", "test", "./..."], "go test", "ok  \tgithub.com/org/pkg\t(cached)"),
        (["uv", "--offline", "run", "pytest"], "pytest", "12 passed in 0.40s"),
        (["python", "-u", "-m", "pytest"], "pytest", "8 passed in 0.25s"),
    ],
)
def test_shell_runner_parses_multi_ecosystem_pass_summaries(
    tmp_path: Path, cmd: list[str], expected_label: str, summary_line: str
) -> None:
    from aiorch.compress.shell_runner import _summarize_noisy_pass, _test_runner_label

    assert _test_runner_label(cmd) == expected_label
    noisy_log = "\n".join([f"detail line {i}" for i in range(80)] + [summary_line])
    summary = _summarize_noisy_pass(expected_label, noisy_log, 42, ".ai-context/local/logs/captures/cap.log")
    assert f"PASS {expected_label}" in summary
    assert estimate_tokens(summary) <= 55
    assert ";" in summary


def test_shell_runner_cargo_test_prefers_nonzero_test_result_over_finished_and_zero_doctests() -> None:
    from aiorch.compress.shell_runner import _summarize_noisy_pass

    cargo_log = "\n".join(
        [f"test scoring::tests::case_{i} ... ok" for i in range(70)]
        + [
            "test result: ok. 6 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s",
            "running 0 tests",
            "test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s",
            "Doc-tests taskpulse_core",
            "running 0 tests",
            "test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s",
            "Finished `test` profile [unoptimized + debuginfo] target(s) in 1.18s",
        ]
    )
    summary = _summarize_noisy_pass("cargo test", cargo_log, 420, ".ai-context/local/logs/captures/cap.log")
    assert "PASS cargo test" in summary
    assert "6 passed" in summary
    assert "Finished `test` profile" not in summary
    assert estimate_tokens(summary) <= 55
