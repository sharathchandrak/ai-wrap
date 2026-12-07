from __future__ import annotations

import sys
from pathlib import Path

import pytest

from aiorch.state.store import init_context
from aiorch.state.tier0 import available_checks, run_check
from aiorch.telemetry.db import daily_savings


def test_tier0_allowlist_pass_fail_and_daily_counter(git_repo: Path) -> None:
    init_context(git_repo)
    checks = available_checks(git_repo)
    assert {"lint", "format_check", "tests"} <= set(checks)

    with pytest.raises(ValueError, match="Unknown check"):
        run_check(git_repo, "rm_rf")

    # Configure repo-level allowlisted checks using the active Python interpreter
    (git_repo / ".ai-context" / "config.toml").write_text(
        'stack = "python"\n\n[checks]\n'
        f'ok_check = ["{sys.executable.replace("\\", "\\\\")}", "-c", "print(\'tier0 ok\')"]\n'
        f'fail_check = ["{sys.executable.replace("\\", "\\\\")}", "-c", "import sys; print(\'boom\'); sys.exit(2)"]\n',
        encoding="utf-8",
    )
    ok_res = run_check(git_repo, "ok_check")
    assert ok_res.ok is True and ok_res.returncode == 0
    assert "tier0 ok" in ok_res.output

    # Offline Ollama during compress_on_fail must not crash run_check
    fail_res = run_check(git_repo, "fail_check", compress_on_fail=True)
    assert fail_res.ok is False and fail_res.returncode == 2
    assert "boom" in fail_res.output
    assert any("log compression skipped" in n for n in fail_res.notes)

    days = daily_savings(git_repo)
    assert days and days[0]["tier0_runs"] == 2
