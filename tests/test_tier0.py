from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from aiorch.compress.filtering import estimate_tokens
from aiorch.compress.ollama_client import OllamaOfflineError
from aiorch.state.store import init_context
from aiorch.state.tier0 import available_checks, run_check
from aiorch.telemetry.db import collect_repo_metrics, connect, daily_savings, get_runtime_state
from tests.conftest import VALID_LOG_JSON, mock_ollama_client


def _captures(repo: Path) -> list[Path]:
    cap = repo / ".ai-context" / "local" / "logs" / "captures"
    return sorted(cap.glob("*.log")) if cap.is_dir() else []


def _configure(repo: Path, **scripts: str) -> None:
    """Register allowlisted checks that run small Python scripts with the active interpreter."""
    body = ""
    for name, source in scripts.items():
        script = repo / "check_scripts" / f"{name}.py"
        script.parent.mkdir(exist_ok=True)
        script.write_text(source, encoding="utf-8")
        body += f"{name} = ['{sys.executable}', '{script}']\n"  # TOML literal strings: no escaping needed
    (repo / ".ai-context" / "config.toml").write_text(f'stack = "python"\n\n[checks]\n{body}', encoding="utf-8")


def _offline(monkeypatch: pytest.MonkeyPatch) -> None:
    def factory() -> object:
        raise OllamaOfflineError("Ollama is not running")

    monkeypatch.setattr("aiorch.compress.log_compressor.make_client", factory)


def test_tier0_allowlist_pass_fail_and_daily_counter(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _offline(monkeypatch)  # never reach a live Ollama on the host
    init_context(git_repo)
    checks = available_checks(git_repo)
    assert {"lint", "format_check", "tests"} <= set(checks)

    with pytest.raises(ValueError, match="Unknown check"):
        run_check(git_repo, "rm_rf")

    _configure(
        git_repo,
        ok_check="print('tier0 ok')\n",
        fail_check="import sys\nprint('boom')\nsys.exit(2)\n",
    )
    ok_res = run_check(git_repo, "ok_check")
    assert ok_res.ok is True and ok_res.returncode == 0
    assert "tier0 ok" in ok_res.output
    assert ok_res.capture_path is None and _captures(git_repo) == []  # short passing check: no capture

    # Offline Ollama during compress_on_fail must not crash run_check; the skeleton is still returned.
    fail_res = run_check(git_repo, "fail_check", compress_on_fail=True)
    assert fail_res.ok is False and fail_res.returncode == 2
    assert "boom" in fail_res.output
    assert fail_res.compressed_digest == ""
    assert fail_res.capture_path and (git_repo / fail_res.capture_path).is_file()

    days = daily_savings(git_repo)
    assert days and days[0]["tier0_runs"] == 2


def test_tier0_redacts_secrets_inside_ansi_sequences(git_repo: Path) -> None:
    init_context(git_repo)
    _configure(
        git_repo,
        leaky="import sys\nprint('\\x1b[31mAPI_KEY=supersecretvalue1234\\x1b[0m')\nsys.exit(1)\n",
    )
    res = run_check(git_repo, "leaky")
    assert "supersecretvalue1234" not in res.output and "\x1b[" not in res.output
    assert "[REDACTED]" in res.output
    assert res.capture_path
    assert "supersecretvalue1234" not in (git_repo / res.capture_path).read_text(encoding="utf-8")


def test_tier0_failure_output_is_a_deduplicated_error_skeleton(git_repo: Path) -> None:
    init_context(git_repo)
    _configure(
        git_repo,
        lint=(
            "import sys\n"
            "print('\\n'.join(f'ok line {i}' for i in range(400)))\n"
            "print('src/app.py:10:5: F401 `os` imported but unused')\n"
            "print('src/app.py:12:1: E501 Line too long')\n"
            "print('Found 2 errors.')\n"
            "sys.exit(1)\n"
        ),
    )
    res = run_check(git_repo, "lint")
    assert res.ok is False
    assert "F401" in res.output and "E501" in res.output and "Found 2 errors." in res.output
    assert "ok line 200" not in res.output  # passing noise is dropped from the skeleton
    assert f"Raw scrubbed log: {res.capture_path}" in res.output


def test_tier0_compress_on_fail_digest_is_overlay_only_and_skeleton_not_duplicated(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    init_context(git_repo)
    monkeypatch.setattr("aiorch.compress.log_compressor.make_client", lambda: mock_ollama_client(VALID_LOG_JSON))
    _configure(
        git_repo,
        tests=(
            "import sys\n"
            "print('\\n'.join(f'tests/t{i}.py::test_{i} PASSED' for i in range(300)))\n"
            "print('Traceback (most recent call last):')\n"
            "print('ModuleNotFoundError: No module named left-pad')\n"
            "print('FAILED tests/test_app.py::test_import - ModuleNotFoundError')\n"
            "sys.exit(1)\n"
        ),
    )
    res = run_check(git_repo, "tests", compress_on_fail=True)
    assert "Missing dependency 'left-pad'" in res.compressed_digest  # verified overlay
    assert "Traceback (most recent call last):" in res.output  # skeleton lives in `output`
    assert "Traceback (most recent call last):" not in res.compressed_digest  # ...and is not duplicated
    assert len(_captures(git_repo)) == 1  # tier0 and log compression share ONE capture
    assert len(res.notes) == len(set(res.notes))


def test_tier0_oversized_passing_check_gets_capture_pointer(git_repo: Path) -> None:
    init_context(git_repo)
    _configure(git_repo, noisy="print('\\n'.join(f'passing test number {i} in module m{i}' for i in range(900)))\n")
    res = run_check(git_repo, "noisy")
    assert res.ok is True and res.capture_path
    assert f"Raw scrubbed log: {res.capture_path}" in res.output
    assert any("omitted" in n for n in res.notes)
    assert len(_captures(git_repo)) == 1


def test_tier0_ansi_only_output_is_treated_as_empty(git_repo: Path) -> None:
    init_context(git_repo)
    _configure(git_repo, quiet="print('\\x1b[0m  ')\n")
    res = run_check(git_repo, "quiet", compress_on_fail=True)
    assert res.ok and res.output == "" and res.capture_path is None and _captures(git_repo) == []


def test_tier0_uninitialized_repo_detects_stack(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text('{"scripts": {"lint": "eslint ."}}', encoding="utf-8")
    assert set(available_checks(tmp_path)) == {"lint", "typecheck", "tests"}  # ts-next, not the "mixed" default

    (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\nversion = "0"\n', encoding="utf-8")
    assert "py_lint" in available_checks(tmp_path)  # genuinely mixed repos still resolve to mixed

    (tmp_path / "package.json").unlink()
    assert {"lint", "format_check", "tests"} <= set(available_checks(tmp_path))
    assert not (tmp_path / ".ai-context").exists()


def test_tier0_uninitialized_repo_run_writes_no_context_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "aiorch.state.tier0.available_checks",
        lambda root: {"fail": [sys.executable, "-c", "import sys; print('E-failure'); sys.exit(1)"]},
    )
    res = run_check(tmp_path, "fail", compress_on_fail=False)
    assert res.ok is False and res.capture_path is None and "E-failure" in res.output
    assert not (tmp_path / ".ai-context").exists()


def test_tier0_deterministic_reduction_credits_savings_without_double_counting(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    init_context(git_repo)
    _configure(
        git_repo,
        noisy_fail=(
            "import sys\n"
            "print('\\n'.join(f'tests/t{i}.py::test_{i} PASSED' for i in range(300)))\n"
            "print('Traceback (most recent call last):')\n"
            "print('ModuleNotFoundError: No module named left_pad')\n"
            "print('FAILED tests/test_app.py::test_import - ModuleNotFoundError')\n"
            "sys.exit(1)\n"
        ),
    )

    res1 = run_check(git_repo, "noisy_fail", compress_on_fail=False)
    assert res1.ok is False and res1.capture_path is not None
    with connect(git_repo) as conn:
        rows1 = [dict(r) for r in conn.execute("SELECT kind, mode, net_tokens_saved FROM compression_runs")]
    assert len(rows1) == 1
    assert rows1[0]["kind"] == "tier0" and rows1[0]["mode"] == "deterministic" and rows1[0]["net_tokens_saved"] > 0
    metrics = collect_repo_metrics(git_repo)
    assert metrics["compression_net_tokens_saved"] == rows1[0]["net_tokens_saved"]
    assert daily_savings(git_repo)[0]["compression_tokens"] == rows1[0]["net_tokens_saved"]

    # compress_on_fail=True delegates recording under kind='tier0' (no duplicate row, no log misattribution)
    monkeypatch.setattr("aiorch.compress.log_compressor.make_client", lambda: mock_ollama_client(VALID_LOG_JSON))
    res2 = run_check(git_repo, "noisy_fail", compress_on_fail=True)
    assert res2.compressed_digest
    with connect(git_repo) as conn:
        rows2 = [dict(r) for r in conn.execute("SELECT kind, mode FROM compression_runs ORDER BY id")]
    assert len(rows2) == 2
    assert all(r["kind"] == "tier0" for r in rows2)
    by_kind = collect_repo_metrics(git_repo)["compression_by_kind"]
    assert by_kind["tier0"]["runs"] == 2 and by_kind["log"]["runs"] == 0


def test_tier0_respects_ai_wrap_no_telemetry(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from aiorch.telemetry.db import get_runtime_state

    init_context(git_repo)
    _configure(git_repo, lint="print('ok')\n")
    monkeypatch.setenv("AI_WRAP_NO_TELEMETRY", "1")
    res = run_check(git_repo, "lint")
    assert res.ok is True and res.returncode == 0
    assert daily_savings(git_repo) == []
    assert collect_repo_metrics(git_repo)["compression_runs"] == 0
    assert get_runtime_state(git_repo, "last_verification") is None


def test_tier0_collapses_noisy_pass_when_captured_and_preserves_short_or_no_telemetry_pass(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    init_context(git_repo)
    _configure(
        git_repo,
        short_ok="print('line 1\\nline 2\\nline 3')\n",
        noisy_ok=(
            "print('\\n'.join(f'tests/test_{i}.py::test_case PASSED' for i in range(199)))\n"
            "print('200 passed, 2 skipped in 1.4s')\n"
        ),
    )

    short_res = run_check(git_repo, "short_ok")
    assert short_res.ok is True
    assert short_res.capture_path is None
    assert short_res.output == "line 1\nline 2\nline 3"

    res = run_check(git_repo, "noisy_ok")
    assert res.ok is True and res.capture_path is not None
    assert (git_repo / res.capture_path).is_file()
    assert estimate_tokens(res.output) <= 55
    assert "PASS noisy_ok" in res.output
    assert "200 passed" in res.output
    assert f"Raw scrubbed log: {res.capture_path}" in res.output
    with connect(git_repo) as conn:
        rows = [dict(r) for r in conn.execute("SELECT kind, mode, net_tokens_saved FROM compression_runs")]
    assert len(rows) == 1 and rows[0]["kind"] == "tier0" and rows[0]["net_tokens_saved"] > 0

    monkeypatch.setenv("AI_WRAP_NO_TELEMETRY", "1")
    no_tel = run_check(git_repo, "noisy_ok")
    assert no_tel.ok is True and no_tel.capture_path is None
    assert "200 passed, 2 skipped in 1.4s" in no_tel.output
    assert "PASS noisy_ok" not in no_tel.output


def test_tier0_records_capture_path_and_excerpt_in_last_verification(git_repo: Path) -> None:
    init_context(git_repo)
    _configure(
        git_repo,
        fail_check="import sys\nprint('AssertionError: expected 1 == 2')\nsys.exit(1)\n",
    )
    res = run_check(git_repo, "fail_check")
    assert res.ok is False and res.capture_path is not None
    raw = get_runtime_state(git_repo, "last_verification")
    assert raw is not None
    ver = json.loads(raw)
    assert ver["capture_path"] == res.capture_path
    assert isinstance(ver.get("excerpt"), str) and ver["excerpt"]
    assert "AssertionError: expected 1 == 2" in ver["excerpt"]


def test_tier0_resolves_command_via_shutil_which(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    init_context(git_repo)
    fake_bin = git_repo / "bin"
    fake_bin.mkdir(exist_ok=True)
    script = git_repo / "fake_npm.py"
    script.write_text("import sys\nprint('shim ok:', ' '.join(sys.argv[1:]))\n", encoding="utf-8")
    if os.name == "nt":
        shim = fake_bin / "fake_npm.cmd"
        shim.write_text(f'@echo off\n"{sys.executable}" "{script}" %*\n', encoding="utf-8")
    else:
        shim = fake_bin / "fake_npm"
        shim.write_text(f'#!/bin/sh\n"{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
        shim.chmod(0o755)

    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}")
    (git_repo / ".ai-context" / "config.toml").write_text(
        'stack = "ts-next"\n\n[checks]\ntypecheck = ["fake_npm", "run", "typecheck"]\n',
        encoding="utf-8",
    )

    res = run_check(git_repo, "typecheck")
    assert res.ok is True
    assert res.returncode == 0
    assert res.command == ["fake_npm", "run", "typecheck"]
    assert "shim ok: run typecheck" in res.output


def test_tier0_detects_companion_nested_rust_checks_in_polyglot_ts_repo(tmp_path: Path) -> None:
    repo = tmp_path / "polyglot"
    repo.mkdir()
    (repo / "package.json").write_text(
        json.dumps(
            {
                "name": "polyglot",
                "scripts": {"lint": "eslint .", "typecheck": "tsc --noEmit", "test": "vitest"},
            }
        ),
        encoding="utf-8",
    )
    (repo / "rust-core").mkdir()
    (repo / "rust-core" / "Cargo.toml").write_text(
        '[package]\nname = "core"\nversion = "0.1.0"\nedition = "2021"\n', encoding="utf-8"
    )
    init_context(repo)
    checks = available_checks(repo)
    assert checks["lint"] == ["npm", "run", "lint"]
    assert checks["typecheck"] == ["npm", "run", "typecheck"]
    assert checks["tests"] == ["npm", "run", "test"]
    assert checks["rust_check"] == ["cargo", "check", "--manifest-path", "rust-core/Cargo.toml"]
    assert checks["rust_test"] == ["cargo", "test", "--manifest-path", "rust-core/Cargo.toml"]


def test_detect_stack_and_tier0_support_depth2_monorepo_without_root_manifest(tmp_path: Path) -> None:
    from aiorch.state.schema import Stack
    from aiorch.state.store import detect_stack

    mono = tmp_path / "monopulse"
    (mono / "apps" / "web").mkdir(parents=True)
    (mono / "apps" / "web" / "package.json").write_text('{"name": "web"}', encoding="utf-8")
    (mono / "services" / "api").mkdir(parents=True)
    (mono / "services" / "api" / "pyproject.toml").write_text('[project]\nname = "api"\n', encoding="utf-8")
    (mono / "crates" / "engine").mkdir(parents=True)
    (mono / "crates" / "engine" / "Cargo.toml").write_text('[package]\nname = "eng"\n', encoding="utf-8")

    assert detect_stack(mono) == Stack.MIXED
    checks = available_checks(mono)
    assert checks["rust_check"] == ["cargo", "check", "--manifest-path", "crates/engine/Cargo.toml"]
    assert checks["rust_test"] == ["cargo", "test", "--manifest-path", "crates/engine/Cargo.toml"]

    # Root manifest continues to win cleanly (e.g. Python repo containing nested ui/package.json).
    py_repo = tmp_path / "pyrepo"
    (py_repo / "ui").mkdir(parents=True)
    (py_repo / "pyproject.toml").write_text('[project]\nname = "py"\n', encoding="utf-8")
    (py_repo / "ui" / "package.json").write_text('{"name": "ui"}', encoding="utf-8")
    assert detect_stack(py_repo) == Stack.PYTHON


def test_tier0_js_skips_phantom_eslint_when_unconfigured_and_enables_when_present(tmp_path: Path) -> None:
    repo = tmp_path / "no_lint"
    repo.mkdir()
    (repo / "package.json").write_text(
        json.dumps({"name": "app", "scripts": {"typecheck": "tsc --noEmit", "test": "vitest run"}}),
        encoding="utf-8",
    )
    assert "lint" not in available_checks(repo)

    (repo / "eslint.config.js").write_text("export default [];\n", encoding="utf-8")
    assert available_checks(repo)["lint"] == ["npx", "eslint", "."]

    dep_repo = tmp_path / "eslint_dep"
    dep_repo.mkdir()
    (dep_repo / "package.json").write_text(
        json.dumps({"name": "app", "devDependencies": {"eslint": "^9.0.0"}, "scripts": {"test": "vitest run"}}),
        encoding="utf-8",
    )
    assert available_checks(dep_repo)["lint"] == ["npx", "eslint", "."]
