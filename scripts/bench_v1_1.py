#!/usr/bin/env python3
"""Offline live benchmark & verification harness for ai-wrap v1.1 (Cycle 1 + Cycle 2).

Runs 100% offline inside an isolated ``tempfile.TemporaryDirectory`` with an isolated
``AI_WRAP_HOME`` and unsets ambient ``AI_WRAP_NO_TELEMETRY`` inside the sandbox so
telemetry/capture assertions remain deterministic.

Usage:
    uv run python scripts/bench_v1_1.py
    uv run python scripts/bench_v1_1.py --strict
    uv run python scripts/bench_v1_1.py --strict --json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from aiorch.compress.filtering import estimate_tokens
from aiorch.hooks import handle_pre_tool
from aiorch.state.ide_sync import sync_ide_shims
from aiorch.state.repomap import build_repo_map
from aiorch.state.schema import Stack, WorkingSetEntry
from aiorch.state.store import init_context, load_state, save_state
from aiorch.state.tier0 import run_check
from aiorch.state.warm_context import refresh_warm_context
from aiorch.telemetry.db import collect_repo_metrics

_ANCHOR_RE = re.compile(r"\[L\d+(?:-\d+)?\]")
_CLEAN_SOURCE = (
    "def clean_alpha(x: int) -> int:\n    return x + 1\n\ndef clean_beta(y: int) -> int:\n    return y * 2\n"
)
_DIRTY_INITIAL = "class DirtyWorker:\n    def run(self, value: int) -> int:\n        return value + 1\n"
_DIRTY_MODIFIED = (
    "class DirtyWorker:\n"
    "    def run(self, value: int) -> int:\n"
    "        return value + 2\n\n"
    "def dirty_helper(name: str) -> str:\n"
    "    return f'hi {name}'\n"
)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout


def _build_isolated_env(home: Path, *, extra_pythonpath: Path | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env["AI_WRAP_HOME"] = str(home)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("AI_WRAP_NO_TELEMETRY", None)
    env.pop("OLLAMA_HOST", None)
    if extra_pythonpath is not None:
        existing = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{extra_pythonpath}{os.pathsep}{existing}" if existing else str(extra_pythonpath)
    return env


def _run_py(
    args: list[str], *, cwd: Path, env: dict[str, str], stdin_text: str | None = None
) -> tuple[int, str, str, float]:
    started = time.perf_counter()
    proc = subprocess.run(
        [sys.executable, *args],
        cwd=cwd,
        env=env,
        input=stdin_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
    return proc.returncode, proc.stdout, proc.stderr, elapsed_ms


def _reduction_pct(raw_tokens: int, emitted_tokens: int) -> float:
    if raw_tokens <= 0:
        return 0.0
    return round(((raw_tokens - emitted_tokens) / raw_tokens) * 100.0, 2)


def _init_bench_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "bench@example.com")
    _git(repo, "config", "user.name", "Bench Runner")
    (repo / "pyproject.toml").write_text('[project]\nname = "bench"\nversion = "0.1.0"\n', encoding="utf-8")
    (repo / "src").mkdir(exist_ok=True)
    (repo / "tests").mkdir(exist_ok=True)
    (repo / "src" / "clean_mod.py").write_text(_CLEAN_SOURCE, encoding="utf-8")
    (repo / "src" / "dirty_mod.py").write_text(_DIRTY_INITIAL, encoding="utf-8")
    (repo / "src" / "large_mod.py").write_text(
        "".join(f"def step_{i}(v: int) -> int:\n    return v + {i}\n" for i in range(90)),
        encoding="utf-8",
    )
    (repo / "tests" / "test_smoke.py").write_text("def test_ok() -> None:\n    assert True\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial commit")

    init_context(repo, name="bench_repo", stack=Stack.PYTHON)
    (repo / "src" / "dirty_mod.py").write_text(_DIRTY_MODIFIED, encoding="utf-8")

    state = load_state(repo)
    state.current_objective = "Verify v1.1 warm resume and shell offload"
    state.next_action = "Run Cycle 1 and Cycle 2 strict checks"
    state.active_working_set = [WorkingSetEntry(path="src/dirty_mod.py", purpose="active worker")]
    save_state(repo, state)
    refresh_warm_context(repo, force=True)


def _check_c1_repomap(repo: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    started = time.perf_counter()
    res = build_repo_map(repo)
    latency_ms = round((time.perf_counter() - started) * 1000, 2)
    has_dirty = "src/dirty_mod.py" in res.text
    has_clean = "src/clean_mod.py" in res.text
    has_anchor = bool(re.search(r"\[L\d+-\d+\]", res.text))
    ranked_first = has_dirty and has_clean and res.text.index("src/dirty_mod.py") < res.text.index("src/clean_mod.py")
    ok = has_dirty and has_anchor and ranked_first
    metrics = {"latency_ms": latency_ms, "files_included": res.files_included, "est_tokens": res.est_tokens}
    check = {
        "name": "cycle1.repomap",
        "ok": ok,
        "detail": f"latency={latency_ms}ms, dirty_before_clean={ranked_first}, anchors={has_anchor}",
    }
    return metrics, check


def _check_c1_session_start(repo: Path, env: dict[str, str], *, strict: bool) -> tuple[dict[str, Any], dict[str, Any]]:
    rc, out, err, latency_ms = _run_py(
        ["-m", "aiorch.entrypoint", "hook-event", "session-start", "--format", "antigravity"],
        cwd=repo,
        env=env,
        stdin_text=json.dumps({"cwd": str(repo)}),
    )
    brief = ""
    if rc == 0 and out.strip():
        try:
            payload = json.loads(out)
            brief = str(payload["injectSteps"][0]["systemMessage"]["systemMessage"])
        except (ValueError, KeyError, IndexError, TypeError):
            brief = ""
    has_anchor = bool(re.search(r"\[L\d+-\d+\]", brief))
    has_warm = "Warm mid-feature context:" in brief
    within_budget = (latency_ms < 1000.0) if strict else True
    ok = rc == 0 and has_anchor and has_warm and within_budget
    detail = f"latency={latency_ms}ms, injected_chars={len(brief)}, warm={has_warm}, anchors={has_anchor}"
    if err.strip() and not ok:
        detail += f", stderr={err.strip()[:80]}"
    metrics = {"latency_ms": latency_ms, "injected_chars": len(brief), "has_warm": has_warm}
    return metrics, {"name": "cycle1.session_start", "ok": ok, "detail": detail}


def _check_c1_cline_shim(repo: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    sync_ide_shims(repo, targets=["cline"])
    shim_path = repo / ".clinerules" / "ai-wrap.md"
    text = shim_path.read_text(encoding="utf-8") if shim_path.is_file() else ""
    has_anchor = bool(_ANCHOR_RE.search(text))
    has_warm = "Warm mid-feature context:" in text
    within_cap = len(text) <= 4900
    ok = bool(text) and has_anchor and has_warm and within_cap
    metrics = {"chars": len(text), "has_warm": has_warm, "has_anchor": has_anchor}
    check = {
        "name": "cycle1.cline_shim",
        "ok": ok,
        "detail": f"chars={len(text)}/4900, warm={has_warm}, anchors={has_anchor}",
    }
    return metrics, check


def _check_c1_tier0(repo: Path, work: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    noisy_script = work / "tier0_noisy_pass.py"
    raw_lines = [f"tests/test_suite_{i:03d}.py::test_behavior_case PASSED" for i in range(199)]
    raw_lines.append("200 passed, 1 skipped in 0.5s")
    raw_text = "\n".join(raw_lines)
    noisy_script.write_text(f"print({raw_text!r})\n", encoding="utf-8")

    cfg_path = repo / ".ai-context" / "config.toml"
    cfg_text = cfg_path.read_text(encoding="utf-8")
    check_block = f'\n[checks]\nbench_pass = ["{Path(sys.executable).as_posix()}", "{noisy_script.as_posix()}"]\n'
    cfg_path.write_text(cfg_text + check_block, encoding="utf-8")

    res = run_check(repo, "bench_pass")
    raw_tokens = estimate_tokens(raw_text)
    emitted_tokens = estimate_tokens(res.output)
    reduction = _reduction_pct(raw_tokens, emitted_tokens)
    cap_exists = bool(res.capture_path) and (repo / str(res.capture_path)).is_file()
    ok = res.ok and cap_exists and emitted_tokens <= 55 and reduction >= 85.0
    metrics = {
        "raw_tokens": raw_tokens,
        "emitted_tokens": emitted_tokens,
        "reduction_pct": reduction,
        "capture_path": res.capture_path,
    }
    check = {
        "name": "cycle1.tier0_noisy_pass",
        "ok": ok,
        "detail": f"emitted={emitted_tokens} tok (<=55), reduction={reduction}% (>=85%), capture={cap_exists}",
    }
    return metrics, check


def _check_c2_fast_path(repo: Path, env: dict[str, str]) -> tuple[dict[str, Any], dict[str, Any]]:
    probe_fast = (
        "import sys, time; t0 = time.perf_counter(); "
        "import aiorch.compress.shell_runner, aiorch.compress.captures, "
        "aiorch.compress.skeleton, aiorch.compress.filtering; "
        "ms = (time.perf_counter() - t0) * 1000; "
        "bad = [m for m in ('pydantic', 'typer') if m in sys.modules]; "
        "assert not bad, f'unexpected modules: {bad}'; "
        "print(f'{ms:.2f}')"
    )
    probe_cli = (
        "import time; t0 = time.perf_counter(); import aiorch.cli; print(f'{(time.perf_counter() - t0) * 1000:.2f}')"
    )
    rc_fast, out_fast, err_fast, wall_fast = _run_py(["-c", probe_fast], cwd=repo, env=env)
    rc_cli, out_cli, _, wall_cli = _run_py(["-c", probe_cli], cwd=repo, env=env)
    fast_import_ms = float(out_fast.strip()) if rc_fast == 0 and out_fast.strip() else -1.0
    cli_import_ms = float(out_cli.strip()) if rc_cli == 0 and out_cli.strip() else -1.0
    faster = 0.0 <= fast_import_ms < cli_import_ms
    ok = rc_fast == 0 and rc_cli == 0 and faster
    detail = f"fast_import={fast_import_ms}ms vs cli_import={cli_import_ms}ms (wall {wall_fast}ms vs {wall_cli}ms)"
    if rc_fast != 0 and err_fast.strip():
        detail += f", err={err_fast.strip()[:80]}"
    metrics = {
        "fast_import_ms": fast_import_ms,
        "cli_import_ms": cli_import_ms,
        "fast_wall_ms": wall_fast,
        "cli_wall_ms": wall_cli,
    }
    return metrics, {"name": "cycle2.fast_path_imports", "ok": ok, "detail": detail}


def _check_c2_noisy_pass_run(repo: Path, work: Path, env: dict[str, str]) -> tuple[dict[str, Any], dict[str, Any]]:
    fake_site = work / "fake_site"
    fake_site.mkdir(exist_ok=True)
    (fake_site / "pytest.py").write_text(
        "import runpy, sys\nrunpy.run_path(sys.argv[1], run_name='__main__')\n",
        encoding="utf-8",
    )
    raw_lines = [f"tests/test_runner_{i:03d}.py::test_case_{i} PASSED" for i in range(249)]
    raw_lines.append("250 passed, 2 skipped in 0.9s")
    raw_text = "\n".join(raw_lines)
    script = work / "c2_noisy_pass.py"
    script.write_text(f"print({raw_text!r})\n", encoding="utf-8")

    run_env = {**env}
    existing_pp = run_env.get("PYTHONPATH", "")
    run_env["PYTHONPATH"] = f"{fake_site}{os.pathsep}{existing_pp}" if existing_pp else str(fake_site)

    net_before = int(collect_repo_metrics(repo)["compression_net_tokens_saved"] or 0)
    rc, out, _, latency_ms = _run_py(
        ["-m", "aiorch.entrypoint", "run", "--", sys.executable, "-m", "pytest", str(script)],
        cwd=repo,
        env=run_env,
    )
    raw_tokens = estimate_tokens(raw_text)
    emitted_tokens = estimate_tokens(out)
    reduction = _reduction_pct(raw_tokens, emitted_tokens)
    cap_dir = repo / ".ai-context" / "local" / "logs" / "captures"
    has_capture = cap_dir.is_dir() and any(cap_dir.glob("*-shell-*.log"))
    net_saved = int(collect_repo_metrics(repo)["compression_net_tokens_saved"] or 0)
    shell_delta = net_saved - net_before
    ok = rc == 0 and reduction >= 85.0 and has_capture and net_saved > 0 and shell_delta > 0
    metrics = {
        "latency_ms": latency_ms,
        "raw_tokens": raw_tokens,
        "emitted_tokens": emitted_tokens,
        "reduction_pct": reduction,
        "net_tokens_saved": net_saved,
        "shell_tokens_saved": shell_delta,
    }
    check = {
        "name": "cycle2.noisy_pass_run",
        "ok": ok,
        "detail": f"rc={rc}, reduction={reduction}% (>=85%), capture={has_capture}, net_saved={net_saved}",
    }
    return metrics, check


def _build_repeated_failure_text() -> str:
    spacer = "\n" + "\n".join(["worker step ok - nominal queue state"] * 10) + "\n"
    blocks = [
        (
            f"2026-12-11T10:00:{i:02d}Z FAILED tests/test_worker.py:42\n"
            f"TimeoutError: req=550e8400-e29b-41d4-a716-44665544{i:04d} elapsed={100 + i}ms ptr=0x7ff000{i:04x}"
        )
        for i in range(1, 13)
    ]
    blocks.append("src/a.py:12: ValueError: bad payload id")
    blocks.append("src/a.py:88: KeyError: 'missing_key'")
    return spacer.lstrip("\n") + spacer.join(blocks) + spacer


def _check_c2_template_folding(repo: Path, work: Path, env: dict[str, str]) -> tuple[dict[str, Any], dict[str, Any]]:
    raw_text = _build_repeated_failure_text()
    script = work / "c2_template_fail.py"
    script.write_text(f"import sys\nprint({raw_text!r})\nsys.exit(1)\n", encoding="utf-8")

    rc, out, _, latency_ms = _run_py(
        ["-m", "aiorch.entrypoint", "run", "--", sys.executable, str(script)],
        cwd=repo,
        env=env,
    )
    raw_tokens = estimate_tokens(raw_text)
    emitted_tokens = estimate_tokens(out)
    reduction = _reduction_pct(raw_tokens, emitted_tokens)
    folded = "repeated 12 times" in out
    first_verbatim = "550e8400-e29b-41d4-a716-446655440001" in out and "550e8400-e29b-41d4-a716-446655440002" not in out
    distinct_kept = "src/a.py:12: ValueError" in out and "src/a.py:88: KeyError" in out
    ok = rc == 1 and reduction >= 60.0 and folded and first_verbatim and distinct_kept
    metrics = {
        "latency_ms": latency_ms,
        "raw_tokens": raw_tokens,
        "emitted_tokens": emitted_tokens,
        "reduction_pct": reduction,
    }
    check = {
        "name": "cycle2.template_folding",
        "ok": ok,
        "detail": (
            f"rc={rc}, reduction={reduction}% (>=60%), folded={folded},"
            f" verbatim={first_verbatim}, distinct={distinct_kept}"
        ),
    }
    return metrics, check


def _check_c2_git_diff_run(repo: Path, env: dict[str, str]) -> tuple[dict[str, Any], dict[str, Any]]:
    (repo / "src" / "large_mod.py").write_text(
        "".join(f"def updated_step_{i}(v: int) -> int:\n    return (v + {i}) * 3\n" for i in range(90)),
        encoding="utf-8",
    )
    raw_diff = _git(repo, "diff")
    changed_lines = sum(
        1 for ln in raw_diff.splitlines() if ln.startswith(("+", "-")) and not ln.startswith(("+++", "---"))
    )
    rc, out, _, latency_ms = _run_py(
        ["-m", "aiorch.entrypoint", "run", "--", "git", "diff"],
        cwd=repo,
        env=env,
    )
    raw_tokens = estimate_tokens(raw_diff)
    emitted_tokens = estimate_tokens(out)
    reduction = _reduction_pct(raw_tokens, emitted_tokens)
    has_hunks = "@@ " in out
    match = re.search(r"Raw scrubbed diff:\s*(\S+)", out)
    cap_exists = bool(match) and (repo / match.group(1)).is_file()
    ok = rc == 0 and changed_lines >= 150 and reduction >= 60.0 and has_hunks and cap_exists
    metrics = {
        "latency_ms": latency_ms,
        "changed_lines": changed_lines,
        "raw_tokens": raw_tokens,
        "emitted_tokens": emitted_tokens,
        "reduction_pct": reduction,
    }
    check = {
        "name": "cycle2.git_diff_run",
        "ok": ok,
        "detail": (
            f"changed={changed_lines} (>=150), reduction={reduction}% (>=60%), hunks={has_hunks}, capture={cap_exists}"
        ),
    }
    return metrics, check


def _pre_tool_expected_ok(out: dict[str, Any], expected: str) -> bool:
    if expected == "bailout":
        return out == {"decision": "allow"}
    cmd_out = str(((out.get("overwrite") or {}).get("CommandLine")) or "")
    return out.get("decision") == expected and " run -- " in cmd_out


def _check_c2_pre_tool_matrix(repo: Path, env: dict[str, str]) -> tuple[dict[str, Any], dict[str, Any]]:
    matrix: tuple[tuple[str, str], ...] = (
        ("git diff --stat", "allow"),
        ("ruff check src/", "allow"),
        ("pytest -q", "ask"),
        ("npm test", "ask"),
        ("git diff --ext-diff", "bailout"),
        ("ruff check --fix-only", "bailout"),
        ("ruff format . # --check", "bailout"),
        ("vitest", "bailout"),
        ("AI_WRAP_RAW=1 pytest", "bailout"),
        ("pytest | head", "bailout"),
    )
    failures: list[str] = []
    for cmd, expected in matrix:
        payload = {"toolCall": {"name": "run_command", "args": {"CommandLine": cmd}}, "cwd": str(repo)}
        out = handle_pre_tool(payload, fmt="antigravity")
        if not _pre_tool_expected_ok(out, expected):
            failures.append(f"inproc:{cmd}->{out}")

    for cmd, expected in (("git diff --stat", "allow"), ("pytest -q", "ask"), ("pytest | head", "bailout")):
        payload = {"toolCall": {"name": "run_command", "args": {"CommandLine": cmd}}, "cwd": str(repo)}
        rc, stdout, _, _ = _run_py(
            ["-m", "aiorch.entrypoint", "hook-event", "pre-tool", "--format", "antigravity"],
            cwd=repo,
            env=env,
            stdin_text=json.dumps(payload),
        )
        parsed = json.loads(stdout) if rc == 0 and stdout.strip() else {"_rc": rc}
        if rc != 0 or not _pre_tool_expected_ok(parsed, expected):
            failures.append(f"subproc:{cmd}->{parsed}")

    passed = len(matrix) - sum(1 for f in failures if f.startswith("inproc:"))
    ok = not failures
    metrics = {"total_cases": len(matrix), "passed_cases": passed, "failures": failures}
    check = {
        "name": "cycle2.pre_tool_matrix",
        "ok": ok,
        "detail": f"{passed}/{len(matrix)} matrix + cold subprocess cases passed",
    }
    return metrics, check


def run_benchmarks(*, strict: bool = False) -> dict[str, Any]:
    """Run Cycle 1 + Cycle 2 offline benchmark checks in an isolated TemporaryDirectory."""
    prev_home = os.environ.get("AI_WRAP_HOME")
    prev_no_tel = os.environ.get("AI_WRAP_NO_TELEMETRY")
    with tempfile.TemporaryDirectory(prefix="ai_wrap_bench_") as tmp:
        work = Path(tmp)
        home = work / "ai_wrap_home"
        home.mkdir(parents=True, exist_ok=True)
        repo = work / "bench_repo"
        env = _build_isolated_env(home)
        os.environ["AI_WRAP_HOME"] = str(home)
        os.environ.pop("AI_WRAP_NO_TELEMETRY", None)
        try:
            _init_bench_repo(repo)
            c1_repomap, chk_repomap = _check_c1_repomap(repo)
            c1_ss, chk_ss = _check_c1_session_start(repo, env, strict=strict)
            c1_cline, chk_cline = _check_c1_cline_shim(repo)
            c1_tier0, chk_tier0 = _check_c1_tier0(repo, work)

            c2_fast, chk_fast = _check_c2_fast_path(repo, env)
            c2_pass, chk_pass = _check_c2_noisy_pass_run(repo, work, env)
            c2_fold, chk_fold = _check_c2_template_folding(repo, work, env)
            c2_diff, chk_diff = _check_c2_git_diff_run(repo, env)
            c2_guard, chk_guard = _check_c2_pre_tool_matrix(repo, env)
        finally:
            if prev_home is None:
                os.environ.pop("AI_WRAP_HOME", None)
            else:
                os.environ["AI_WRAP_HOME"] = prev_home
            if prev_no_tel is not None:
                os.environ["AI_WRAP_NO_TELEMETRY"] = prev_no_tel

    checks = [chk_repomap, chk_ss, chk_cline, chk_tier0, chk_fast, chk_pass, chk_fold, chk_diff, chk_guard]
    return {
        "healthy": all(c["ok"] for c in checks),
        "cycle1": {
            "repomap": c1_repomap,
            "session_start": c1_ss,
            "cline_shim": c1_cline,
            "tier0_noisy_pass": c1_tier0,
        },
        "cycle2": {
            "fast_path": c2_fast,
            "noisy_pass_run": c2_pass,
            "template_folding": c2_fold,
            "git_diff_run": c2_diff,
            "pre_tool_matrix": c2_guard,
        },
        "checks": checks,
    }


def _print_table(report: dict[str, Any]) -> None:
    print("ai-wrap v1.1 Benchmark Report (Cycle 1 + Cycle 2)")
    print("-" * 78)
    for chk in report["checks"]:
        status = "PASS" if chk["ok"] else "FAIL"
        print(f"[{status}] {chk['name']:<26} {chk['detail']}")
    print("-" * 78)
    passed = sum(1 for c in report["checks"] if c["ok"])
    print(f"Summary: {passed}/{len(report['checks'])} checks passed (healthy={report['healthy']})")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="emit JSON report to stdout")
    parser.add_argument("--strict", action="store_true", help="enforce strict SLA checks and exit non-zero on failure")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    report = run_benchmarks(strict=args.strict)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        _print_table(report)
    return 0 if (report["healthy"] or not args.strict) else 1


if __name__ == "__main__":
    raise SystemExit(main())
