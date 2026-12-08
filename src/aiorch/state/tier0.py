"""Allowlisted deterministic Tier 0 check runner (zero-token verification, D5-safe)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from aiorch.compress.log_compressor import run_log_compression, truncate_log
from aiorch.compress.ollama_client import OllamaError
from aiorch.compress.schemas import render_log_brief
from aiorch.compress.service import CompressorInputError
from aiorch.config import load_repo_config
from aiorch.state.schema import Stack
from aiorch.state.store import StateError, context_dir, load_state
from aiorch.telemetry.db import record_tier0_run, set_runtime_state

_JS_DEFAULTS: dict[str, list[str]] = {
    "lint": ["npx", "eslint", "."],
    "typecheck": ["npx", "tsc", "--noEmit"],
    "tests": ["npx", "vitest", "run"],
}

DEFAULT_CHECKS: dict[Stack, dict[str, list[str]]] = {
    Stack.PYTHON: {
        "lint": ["uv", "run", "ruff", "check", "."],
        "format_check": ["uv", "run", "ruff", "format", "--check", "."],
        "tests": ["uv", "run", "pytest"],
    },
    Stack.TS_NEXT: {k: list(v) for k, v in _JS_DEFAULTS.items()},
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


def _venv_tool(root: Path, tool: str) -> str | None:
    for candidate in (
        root / ".venv" / "Scripts" / f"{tool}.exe",
        root / ".venv" / "bin" / tool,
    ):
        if candidate.is_file():
            return str(candidate)
    return None


def _python_tool_cmd(root: Path, tool: str) -> list[str]:
    if (root / "uv.lock").is_file() and shutil.which("uv"):
        return ["uv", "run", tool]
    if (root / "poetry.lock").is_file() and shutil.which("poetry"):
        return ["poetry", "run", tool]
    if local := _venv_tool(root, tool):
        return [local]
    if shutil.which(tool):
        return [tool]
    if shutil.which("uv"):
        return ["uv", "run", tool]
    return [sys.executable, "-m", tool]


def _detect_python_checks(root: Path) -> dict[str, list[str]]:
    return {
        "lint": [*_python_tool_cmd(root, "ruff"), "check", "."],
        "format_check": [*_python_tool_cmd(root, "ruff"), "format", "--check", "."],
        "tests": _python_tool_cmd(root, "pytest"),
    }


def _js_package_manager(root: Path) -> str:
    if (root / "pnpm-lock.yaml").is_file():
        return "pnpm"
    if (root / "yarn.lock").is_file():
        return "yarn"
    if (root / "bun.lock").is_file() or (root / "bun.lockb").is_file():
        return "bun"
    return "npm"


def _package_scripts(root: Path) -> dict[str, str]:
    pkg_file = root / "package.json"
    if not pkg_file.is_file():
        return {}
    try:
        data = json.loads(pkg_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    scripts = data.get("scripts") if isinstance(data, dict) else None
    return scripts if isinstance(scripts, dict) else {}


def _detect_js_checks(root: Path) -> dict[str, list[str]]:
    pm = _js_package_manager(root)
    scripts = _package_scripts(root)
    checks: dict[str, list[str]] = {}
    for check_name, script_name in (("lint", "lint"), ("typecheck", "typecheck"), ("tests", "test")):
        if script_name in scripts:
            checks[check_name] = [pm, "run", script_name]
        else:
            checks[check_name] = list(_JS_DEFAULTS[check_name])
    return checks


def _detect_generic_checks(root: Path) -> dict[str, list[str]]:
    if (root / "go.mod").is_file():
        return {"vet": ["go", "vet", "./..."], "tests": ["go", "test", "./..."]}
    if (root / "Cargo.toml").is_file():
        return {"check": ["cargo", "check"], "tests": ["cargo", "test"]}
    return {}


def detect_checks(root: Path, stack: Stack) -> dict[str, list[str]]:
    """Detect toolchain-appropriate default Tier 0 checks for a repository."""
    if stack == Stack.PYTHON:
        return _detect_python_checks(root)
    if stack == Stack.TS_NEXT:
        return _detect_js_checks(root)
    if stack == Stack.MIXED:
        py = _detect_python_checks(root)
        js = _detect_js_checks(root)
        return {
            "py_lint": py["lint"],
            "py_tests": py["tests"],
            "ts_lint": js["lint"],
            "ts_typecheck": js["typecheck"],
            "ts_tests": js["tests"],
        }
    return _detect_generic_checks(root)


def available_checks(root: Path) -> dict[str, list[str]]:
    """Return allowlisted check commands for a repository (detected stack defaults + [checks])."""
    repo_cfg = load_repo_config(root)
    try:
        stack = load_state(root).project.stack
    except StateError:
        try:
            stack = Stack(repo_cfg.stack)
        except ValueError:
            stack = Stack.GENERIC

    checks = detect_checks(root, stack)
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
    if context_dir(root).is_dir():
        try:
            payload = json.dumps(
                {
                    "check": name,
                    "ok": returncode == 0,
                    "returncode": returncode,
                    "duration_ms": duration_ms,
                    "ts": datetime.now(UTC).isoformat(),
                }
            )
            set_runtime_state(root, "last_verification", payload)
        except Exception:
            pass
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
