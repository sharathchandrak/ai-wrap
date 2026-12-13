"""Pure-stdlib <50ms shell command wrapper for `ai-wrap run -- <cmd...>` (D5-safe).

Deliberately avoids importing pydantic, typer, rich, httpx, aiorch.state, or aiorch.telemetry.db
so cold-start execution completes in <50ms while enforcing Lossless Rules 1-3 and recording
deterministic savings into SQLite telemetry v3 when `.ai-context/SESSION_STATE.json` is present.
"""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO

from aiorch.compress.captures import CaptureSlice, bound_capture_text, write_capture
from aiorch.compress.filtering import (
    estimate_tokens,
    filter_and_truncate,
    normalize_newlines,
    scrub_secrets,
    shared_context_root,
    split_diff,
    strip_ansi,
    truncate_log,
)
from aiorch.compress.skeleton import build_diff_skeleton, build_log_skeleton

_SMALL_OUTPUT_MAX_LINES = 60
_SMALL_OUTPUT_MAX_TOKENS = 400
_NOISY_PASS_MAX_CHARS = 200  # <= 50 tokens at ~4 chars/token
_DIFF_INPUT_BUDGET_TOKENS = 6000
_DIFF_MAX_FILES = 40
_DIFF_SKELETON_BUDGET_TOKENS = 1200
_LOG_SKELETON_BUDGET_TOKENS = 1500
_LOCAL_SCHEMA_VERSION = 3
_TRUTHY_ENV = frozenset({"1", "true", "yes", "on"})
_DIRECT_TEST_RUNNERS = frozenset(
    {
        "pytest",
        "ruff",
        "vitest",
        "jest",
        "tsc",
        "mypy",
        "pyright",
        "eslint",
        "biome",
        "npm",
        "pnpm",
        "yarn",
        "bun",
        "cargo",
        "go",
    }
)
_COMPOUND_LABEL_RUNNERS = frozenset({"npm", "pnpm", "yarn", "bun", "cargo", "go"})
_SCRIPT_RUN_TOOLS = frozenset({"npm", "pnpm", "yarn", "bun"})
_JS_PKG_VALUE_PRE_FLAGS = frozenset({"-w", "--workspace", "--prefix", "-C", "--filter"})
_JS_PKG_BOOL_PRE_FLAGS = frozenset({"--workspaces", "-ws"})
_JS_PKG_EQ_PRE_PREFIXES = ("--workspace=", "--prefix=", "--filter=")
_UV_TEST_RUNNERS = frozenset({"pytest", "ruff", "mypy", "pyright", "unittest"})
_NPX_TEST_RUNNERS = frozenset({"vitest", "jest", "tsc", "eslint", "biome", "pyright"})
_GIT_ARG_FLAGS = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env"})

_PASS_RESULT_SUMMARY_RE = re.compile(
    r"(?:"
    r"\b\d+\s+(?:passed|skipped|warnings?|xfailed|xpassed|deselected|files?\s+(?:already\s+formatted|left\s+unchanged))\b"
    r"|All checks passed"
    r"|test result:\s*ok"
    r"|Test Files\s+\d+\s+passed"
    r"|Test Suites:\s+\d+\s+passed"
    r"|Tests:\s+\d+\s+passed"
    r"|Ran \d+ tests? in \d"
    r"|Success:\s+no issues found in \d+ source files?"
    r"|\b0 errors,\s+\d+\s+warnings?"
    r"|Found 0 errors"
    r"|Checked \d+ files? in"
    r"|^ok\s+\S+\s+(?:\d|\(cached\))"
    r")",
    re.IGNORECASE,
)
_PASS_BUILD_SUMMARY_RE = re.compile(r"Finished\s+`?[\w-]+`?\s+profile", re.IGNORECASE)
_ZERO_CARGO_RESULT_RE = re.compile(r"test result:\s*ok\.\s*0\s+passed\b", re.IGNORECASE)

# Must stay identical to src/aiorch/telemetry/db.py::_LOCAL_DDL_STATEMENTS (schema v3).
_LOCAL_DDL_STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS compression_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,               -- 'diff' | 'log'
    model TEXT NOT NULL,
    status TEXT NOT NULL,             -- 'ok' | 'error'
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    eval_tokens INTEGER NOT NULL DEFAULT 0,
    input_est_tokens INTEGER NOT NULL DEFAULT 0,
    ttft_ms INTEGER NOT NULL DEFAULT 0,
    total_ms INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    mode TEXT NOT NULL DEFAULT 'hybrid',
    fidelity_status TEXT NOT NULL DEFAULT 'not_applicable',
    raw_est_tokens INTEGER NOT NULL DEFAULT 0,
    emitted_est_tokens INTEGER NOT NULL DEFAULT 0,
    net_tokens_saved INTEGER NOT NULL DEFAULT 0,
    fidelity_warning TEXT NOT NULL DEFAULT ''
)""",
    """CREATE TABLE IF NOT EXISTS provider_windows (
    provider TEXT NOT NULL,
    bucket_start TEXT NOT NULL,
    requests INTEGER NOT NULL DEFAULT 0,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (provider, bucket_start)
)""",
    """CREATE TABLE IF NOT EXISTS cooldowns (
    provider TEXT PRIMARY KEY,
    until TEXT NOT NULL,
    reason TEXT
)""",
    """CREATE TABLE IF NOT EXISTS request_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    provider TEXT,
    model TEXT,
    tier TEXT,
    route_reason TEXT,
    status INTEGER,
    failover_from TEXT,
    prompt_tokens INTEGER DEFAULT 0,
    completion_tokens INTEGER DEFAULT 0,
    latency_ms INTEGER DEFAULT 0,
    error TEXT
)""",
    "CREATE INDEX IF NOT EXISTS idx_request_log_provider_ts ON request_log (provider, ts)",
    """CREATE TABLE IF NOT EXISTS runtime_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS savings_daily (
    day TEXT PRIMARY KEY,
    local_tokens INTEGER NOT NULL DEFAULT 0,
    cloud_tokens INTEGER NOT NULL DEFAULT 0,
    compression_tokens INTEGER NOT NULL DEFAULT 0,
    cache_hits INTEGER NOT NULL DEFAULT 0,
    cache_tokens_saved INTEGER NOT NULL DEFAULT 0,
    tier0_runs INTEGER NOT NULL DEFAULT 0
)""",
    """CREATE TABLE IF NOT EXISTS handoff_checkpoints (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    head_sha TEXT NOT NULL DEFAULT '',
    branch TEXT NOT NULL DEFAULT '',
    objective TEXT NOT NULL DEFAULT '',
    next_action TEXT NOT NULL DEFAULT '',
    trigger TEXT NOT NULL DEFAULT 'update',
    state_json TEXT NOT NULL,
    handoff_md TEXT NOT NULL
)""",
    "CREATE INDEX IF NOT EXISTS idx_handoff_checkpoints_ts ON handoff_checkpoints (ts)",
)


def _telemetry_disabled() -> bool:
    return os.environ.get("AI_WRAP_NO_TELEMETRY", "").strip().lower() in _TRUTHY_ENV


def _parse_cmd(argv: list[str]) -> list[str]:
    args = list(argv)
    if args and args[0] == "--":
        args = args[1:]
    return args


def _find_context_root(start: Path) -> Path | None:
    """Walk upward from start to find `.ai-context/SESSION_STATE.json` bounded by .git or $HOME."""
    try:
        resolved = start.resolve()
    except OSError:
        resolved = start
    if resolved.is_file():
        resolved = resolved.parent
    home = Path.home().resolve()
    for candidate in (resolved, *resolved.parents):
        if (candidate / ".ai-context" / "SESSION_STATE.json").is_file():
            return candidate
        if (candidate / ".git").exists() or candidate == home:
            return None
    return None


def _write_stream(stream: TextIO, text: str) -> None:
    try:
        stream.write(text)
    except UnicodeEncodeError:
        encoding = getattr(stream, "encoding", None) or "utf-8"
        stream.write(text.encode(encoding, errors="replace").decode(encoding, errors="replace"))


def _exe_stem(token: str) -> str:
    return Path(token).stem.lower()


def _git_subcommand(cmd: list[str]) -> str:
    idx = 1
    while idx < len(cmd):
        tok = cmd[idx]
        if tok in _GIT_ARG_FLAGS:
            idx += 2
            continue
        if tok.startswith("-"):
            idx += 1
            continue
        return tok
    return ""


def _uv_runner_label(cmd: list[str]) -> str | None:
    if len(cmd) < 3:
        return None
    idx = 1
    while idx < len(cmd) and cmd[idx].startswith("-"):
        idx += 1
    if idx >= len(cmd) or cmd[idx] != "run":
        return None
    for tok in cmd[idx + 1 :]:
        if not tok.startswith("-"):
            stem = _exe_stem(tok)
            return stem if stem in _UV_TEST_RUNNERS else None
    return None


def _python_runner_label(cmd: list[str]) -> str | None:
    idx = 1
    while idx < len(cmd) and cmd[idx].startswith("-") and cmd[idx] != "-m":
        idx += 1
    if idx + 1 < len(cmd) and cmd[idx] == "-m":
        stem = _exe_stem(cmd[idx + 1])
        return stem if stem in _UV_TEST_RUNNERS else None
    return None


def _npx_runner_label(cmd: list[str]) -> str | None:
    exe = _exe_stem(cmd[0])
    idx = 1
    while idx < len(cmd):
        tok = cmd[idx]
        if tok in {"-p", "--package"}:
            idx += 2
            continue
        if tok.startswith("-"):
            idx += 1
            continue
        stem = _exe_stem(tok)
        return f"{exe} {stem}" if stem in _NPX_TEST_RUNNERS else None
    return None


def _skip_js_pkg_pre_flags(cmd: list[str], start: int = 1) -> int:
    idx = start
    while idx < len(cmd):
        tok = cmd[idx]
        if tok in _JS_PKG_VALUE_PRE_FLAGS:
            if idx + 1 >= len(cmd):
                return len(cmd)
            idx += 2
            continue
        if tok in _JS_PKG_BOOL_PRE_FLAGS or tok.startswith(_JS_PKG_EQ_PRE_PREFIXES):
            idx += 1
            continue
        break
    return idx


def _test_runner_label(cmd: list[str]) -> str | None:
    exe = _exe_stem(cmd[0])
    if exe in _DIRECT_TEST_RUNNERS:
        if exe in _SCRIPT_RUN_TOOLS:
            idx = _skip_js_pkg_pre_flags(cmd)
            if idx + 1 < len(cmd) and cmd[idx] == "run" and not cmd[idx + 1].startswith("-"):
                return f"{exe} run {cmd[idx + 1]}"
            if idx < len(cmd) and not cmd[idx].startswith("-"):
                return f"{exe} {cmd[idx]}"
            return exe
        if exe in _COMPOUND_LABEL_RUNNERS and len(cmd) >= 2 and not cmd[1].startswith("-"):
            return f"{exe} {cmd[1]}"
        return exe
    if exe in {"npx", "pnpx"}:
        return _npx_runner_label(cmd)
    if exe == "uv":
        return _uv_runner_label(cmd)
    if exe.startswith("python"):
        return _python_runner_label(cmd)
    return None


def _extract_pass_summary_line(combined: str) -> str:
    tail = [line.strip().strip("=").strip() for line in combined.splitlines() if line.strip()][-30:]
    fallback_result = ""
    fallback_build = ""
    for cleaned in reversed(tail):
        if _PASS_RESULT_SUMMARY_RE.search(cleaned):
            if not _ZERO_CARGO_RESULT_RE.search(cleaned):
                return cleaned
            if not fallback_result:
                fallback_result = cleaned
        elif not fallback_build and _PASS_BUILD_SUMMARY_RE.search(cleaned):
            fallback_build = cleaned
    return fallback_result or fallback_build


def _summarize_noisy_pass(label: str, combined: str, duration_ms: int, capture_path: str) -> str:
    """Collapse an oversized passing runner log to <= 50 tokens when a capture file exists."""
    line_count = len(combined.splitlines())
    prefix = f"PASS {label} ({duration_ms}ms, {line_count} lines"
    footer = f"\nRaw scrubbed log: {capture_path}"
    summary = _extract_pass_summary_line(combined)
    if summary:
        budget = _NOISY_PASS_MAX_CHARS - len(prefix) - len("; )") - len(footer)
        if budget >= 12:
            if len(summary) > budget:
                summary = summary[: budget - 3].rstrip() + "..."
            return f"{prefix}; {summary}){footer}"
    return f"{prefix}){footer}"


def _combine_output(stdout: str, stderr: str) -> str:
    parts = [p for p in (stdout, stderr) if p]
    if not parts:
        return ""
    joined = parts[0]
    for part in parts[1:]:
        if joined and not joined.endswith(("\n", "\r")):
            joined += "\n"
        joined += part
    cleaned = normalize_newlines(scrub_secrets(strip_ansi(joined)))
    return cleaned if cleaned.strip() else ""


def _run_subprocess(cmd: list[str], cwd: Path) -> tuple[int, str, int] | None:
    resolved_exe = shutil.which(cmd[0]) or cmd[0]
    started = time.perf_counter()
    try:
        proc = subprocess.run(
            [resolved_exe, *cmd[1:]],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except (FileNotFoundError, OSError) as exc:
        _write_stream(sys.stderr, f"ai-wrap run: command not found ({cmd[0]}): {exc}\n")
        return None
    duration_ms = int((time.perf_counter() - started) * 1000)
    combined = _combine_output(proc.stdout, proc.stderr)
    return proc.returncode, combined, duration_ms


def _format_output(
    cmd: list[str],
    combined: str,
    returncode: int,
    duration_ms: int,
    capture_path: str | None,
    cap_slice: CaptureSlice,
) -> str:
    if _exe_stem(cmd[0]) == "git" and _git_subcommand(cmd) == "diff":
        files = split_diff(combined)
        if files:
            filtered = filter_and_truncate(
                files,
                input_budget_tokens=_DIFF_INPUT_BUDGET_TOKENS,
                max_files=_DIFF_MAX_FILES,
            )
            return build_diff_skeleton(
                filtered.kept_files,
                notes=filtered.notes,
                capture_path=capture_path,
                budget_tokens=_DIFF_SKELETON_BUDGET_TOKENS,
            )

    runner_label = _test_runner_label(cmd) if returncode == 0 else None
    if runner_label is not None:
        if capture_path is not None:
            return _summarize_noisy_pass(runner_label, combined, duration_ms, capture_path)
        truncated, _notes = truncate_log(combined, budget_tokens=_LOG_SKELETON_BUDGET_TOKENS)
        return truncated

    skeleton, _notes = build_log_skeleton(
        combined,
        budget_tokens=_LOG_SKELETON_BUDGET_TOKENS,
        capture_path=capture_path,
        capture_slice=cap_slice,
    )
    return skeleton


def _ensure_v3_schema(conn: sqlite3.Connection, *, existed: bool) -> bool:
    cur_ver = int(conn.execute("PRAGMA user_version;").fetchone()[0])
    if cur_ver == _LOCAL_SCHEMA_VERSION:
        return True
    if cur_ver != 0 or existed:
        return False
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("BEGIN IMMEDIATE")
    try:
        for statement in _LOCAL_DDL_STATEMENTS:
            conn.execute(statement)
        conn.execute(f"PRAGMA user_version = {_LOCAL_SCHEMA_VERSION};")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return True


def _record_shell_telemetry(root: Path | None, raw_text: str, emitted_text: str, duration_ms: int) -> None:
    if _telemetry_disabled() or root is None:
        return
    ctx_dir = root / ".ai-context"
    if not ctx_dir.is_dir():
        return
    raw_tokens = estimate_tokens(raw_text)
    emitted_tokens = estimate_tokens(emitted_text)
    if raw_tokens <= emitted_tokens:
        return
    net_saved = raw_tokens - emitted_tokens
    db_file = shared_context_root(root) / ".ai-context" / "local" / "telemetry.db"
    conn: sqlite3.Connection | None = None
    try:
        existed = db_file.is_file() and db_file.stat().st_size > 0
        db_file.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(db_file, timeout=2.0, isolation_level="")
        conn.execute("PRAGMA busy_timeout=2000;")
        if not _ensure_v3_schema(conn, existed=existed):
            return
        now = datetime.now(UTC)
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO compression_runs (ts, kind, model, status, prompt_tokens, eval_tokens,"
            " input_est_tokens, ttft_ms, total_ms, error, mode, fidelity_status, raw_est_tokens,"
            " emitted_est_tokens, net_tokens_saved, fidelity_warning)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                now.isoformat(),
                "shell",
                "deterministic",
                "ok",
                0,
                0,
                raw_tokens,
                0,
                duration_ms,
                "",
                "deterministic",
                "not_applicable",
                raw_tokens,
                emitted_tokens,
                net_saved,
                "",
            ),
        )
        conn.execute(
            "INSERT INTO savings_daily"
            " (day, local_tokens, cloud_tokens, compression_tokens, cache_hits, cache_tokens_saved, tier0_runs)"
            " VALUES (?,0,0,?,0,0,0)"
            " ON CONFLICT(day) DO UPDATE SET"
            " compression_tokens = compression_tokens + excluded.compression_tokens",
            (now.strftime("%Y-%m-%d"), max(0, net_saved)),
        )
        conn.commit()
    except (sqlite3.Error, OSError, ValueError):
        if conn is not None:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
    finally:
        if conn is not None:
            conn.close()


def run_shell_cli(argv: list[str], *, cwd: Path | None = None) -> int:
    """Execute a wrapped shell command, enforcing Lossless Rules 1-3 in pure stdlib (<50ms)."""
    cmd = _parse_cmd(argv)
    if not cmd:
        _write_stream(sys.stderr, "Usage: ai-wrap run -- <command> [args...]\n")
        return 2

    work_dir = cwd if cwd is not None else Path.cwd()
    result = _run_subprocess(cmd, work_dir)
    if result is None:
        return 127
    returncode, combined, duration_ms = result
    if not combined:
        return returncode

    if len(combined.splitlines()) <= _SMALL_OUTPUT_MAX_LINES and estimate_tokens(combined) <= _SMALL_OUTPUT_MAX_TOKENS:
        _write_stream(sys.stdout, combined)
        return returncode

    body = combined.rstrip("\n")
    root = _find_context_root(work_dir)
    if root is not None:
        capture_path, cap_slice = write_capture(root, kind="shell", scrubbed_text=body)
    else:
        capture_path, cap_slice = None, bound_capture_text(body)

    emitted = _format_output(cmd, body, returncode, duration_ms, capture_path, cap_slice)
    _record_shell_telemetry(root, body, emitted, duration_ms)
    _write_stream(sys.stdout, emitted if emitted.endswith("\n") else f"{emitted}\n")
    return returncode
