"""Allowlisted deterministic Tier 0 check runner (zero-token verification, D5-safe)."""

from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from aiorch.compress.log_compressor import run_log_compression, truncate_log
from aiorch.compress.ollama_client import OllamaError
from aiorch.compress.schemas import render_log_brief
from aiorch.compress.service import CompressorInputError
from aiorch.config import load_repo_config
from aiorch.state.schema import Stack
from aiorch.state.store import StateError, load_state
from aiorch.telemetry.db import record_tier0_run

DEFAULT_CHECKS: dict[Stack, dict[str, list[str]]] = {
    Stack.PYTHON: {
        "lint": ["uv", "run", "ruff", "check", "."],
        "format_check": ["uv", "run", "ruff", "format", "--check", "."],
        "tests": ["uv", "run", "pytest"],
    },
    Stack.TS_NEXT: {
        "lint": ["npx", "eslint", "."],
        "typecheck": ["npx", "tsc", "--noEmit"],
        "tests": ["npx", "vitest", "run"],
    },
    Stack.MIXED: {
        "py_lint": ["uv", "run", "ruff", "check", "."],
        "py_tests": ["uv", "run", "pytest"],
        "ts_lint": ["npx", "eslint", "."],
        "ts_typecheck": ["npx", "tsc", "--noEmit"],
        "ts_tests": ["npx", "vitest", "run"],
    },
    Stack.GENERIC: {},
}


@dataclass
class Tier0Result:
    name: str
    command: list[str]
    returncode: int
    ok: bool
    duration_ms: int
    output: str
    compressed_digest: str = ""
    notes: list[str] = field(default_factory=list)


def available_checks(root: Path) -> dict[str, list[str]]:
    """Return allowlisted check commands for a repository (stack defaults + [checks])."""
    repo_cfg = load_repo_config(root)
    try:
        stack = load_state(root).project.stack
    except StateError:
        try:
            stack = Stack(repo_cfg.stack)
        except ValueError:
            stack = Stack.GENERIC

    checks = {name: list(argv) for name, argv in DEFAULT_CHECKS.get(stack, {}).items()}
    for name, argv in repo_cfg.checks.items():
        if argv:
            checks[name] = [str(part) for part in argv]
        else:
            checks.pop(name, None)
    return checks


def _compress_failure(root: Path, combined: str, notes: list[str]) -> str:
    if not combined.strip():
        return ""
    try:
        outcome = run_log_compression(root, combined)
        notes.extend(outcome.notes)
        return render_log_brief(outcome.summary)  # type: ignore[arg-type]
    except (OllamaError, CompressorInputError) as exc:
        notes.append(f"log compression skipped: {exc}")
        return ""


def run_check(
    root: Path, name: str, *, timeout: float = 120.0, compress_on_fail: bool = False
) -> Tier0Result:
    """Execute one allowlisted Tier 0 command without shell interpolation."""
    checks = available_checks(root)
    argv = checks.get(name)
    if not argv:
        known = ", ".join(sorted(checks)) or "(none configured in .ai-context/config.toml [checks])"
        raise ValueError(f"Unknown check '{name}'. Available: {known}")

    started = time.perf_counter()
    try:
        proc = subprocess.run(
            argv,
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        returncode = proc.returncode
        combined = "\n".join(p for p in (proc.stdout.strip(), proc.stderr.strip()) if p)
    except FileNotFoundError as exc:
        returncode = 127
        combined = f"Command not found ({argv[0]}): {exc}"
    except subprocess.TimeoutExpired:
        returncode = 124
        combined = f"Check '{name}' timed out after {timeout:.0f}s."

    duration_ms = int((time.perf_counter() - started) * 1000)
    record_tier0_run(root)
    truncated, notes = truncate_log(combined, budget_tokens=1500) if combined else ("", [])
    digest = _compress_failure(root, combined, notes) if (returncode != 0 and compress_on_fail) else ""
    return Tier0Result(
        name=name,
        command=argv,
        returncode=returncode,
        ok=(returncode == 0),
        duration_ms=duration_ms,
        output=truncated,
        compressed_digest=digest,
        notes=notes,
    )
