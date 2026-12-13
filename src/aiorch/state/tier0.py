"""Allowlisted deterministic Tier 0 check runner (zero-token verification, D5-safe)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from aiorch.compress.captures import CaptureSlice, write_capture
from aiorch.compress.filtering import estimate_tokens, normalize_newlines, scrub_secrets, strip_ansi, truncate_log
from aiorch.compress.log_compressor import run_log_compression
from aiorch.compress.schemas import render_log_brief
from aiorch.compress.service import CompressorInputError
from aiorch.compress.skeleton import build_log_skeleton
from aiorch.config import load_repo_config
from aiorch.state.schema import Stack
from aiorch.state.store import StateError, context_dir, detect_stack, load_state
from aiorch.telemetry.db import RunMetrics, record_run, record_tier0_run, set_runtime_state, telemetry_disabled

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
    capture_path: str | None = None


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


_ESLINT_CONFIG_FILES = (
    "eslint.config.js",
    "eslint.config.mjs",
    "eslint.config.cjs",
    "eslint.config.ts",
    "eslint.config.mts",
    "eslint.config.cts",
    ".eslintrc",
    ".eslintrc.js",
    ".eslintrc.cjs",
    ".eslintrc.mjs",
    ".eslintrc.json",
    ".eslintrc.yaml",
    ".eslintrc.yml",
)


def _package_json_data(root: Path) -> dict:
    pkg_file = root / "package.json"
    if not pkg_file.is_file():
        return {}
    try:
        data = json.loads(pkg_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _package_scripts(root: Path) -> dict[str, str]:
    scripts = _package_json_data(root).get("scripts")
    return scripts if isinstance(scripts, dict) else {}


def _has_eslint_setup(root: Path, pkg_data: dict) -> bool:
    if any((root / cfg_name).is_file() for cfg_name in _ESLINT_CONFIG_FILES):
        return True
    for dep_key in ("dependencies", "devDependencies"):
        deps = pkg_data.get(dep_key)
        if isinstance(deps, dict) and "eslint" in deps:
            return True
    return False


def _detect_js_checks(root: Path) -> dict[str, list[str]]:
    pm = _js_package_manager(root)
    pkg_data = _package_json_data(root)
    raw_scripts = pkg_data.get("scripts")
    scripts = raw_scripts if isinstance(raw_scripts, dict) else {}
    checks: dict[str, list[str]] = {}
    if "lint" in scripts:
        checks["lint"] = [pm, "run", "lint"]
    elif _has_eslint_setup(root, pkg_data):
        checks["lint"] = list(_JS_DEFAULTS["lint"])
    for check_name, script_name in (("typecheck", "typecheck"), ("tests", "test")):
        if script_name in scripts:
            checks[check_name] = [pm, "run", script_name]
        else:
            checks[check_name] = list(_JS_DEFAULTS[check_name])
    return checks


_COMPANION_SKIP_DIRS = frozenset(
    {".git", ".ai-context", "node_modules", ".venv", "venv", "dist", "build", "target", ".next", ".worktrees"}
)


def _iter_visible_subdirs(directory: Path) -> list[Path]:
    try:
        entries = sorted(directory.iterdir(), key=lambda p: p.name)
    except OSError:
        return []
    return [d for d in entries if not d.name.startswith(".") and d.name not in _COMPANION_SKIP_DIRS and d.is_dir()]


def _find_manifest(root: Path, filename: str) -> str | None:
    if (root / filename).is_file():
        return ""
    children = _iter_visible_subdirs(root)
    for child in children:
        if (child / filename).is_file():
            return f"{child.name}/{filename}"
    for child in children:
        for grand in _iter_visible_subdirs(child):
            if (grand / filename).is_file():
                return f"{child.name}/{grand.name}/{filename}"
    return None


def _detect_companion_checks(root: Path, existing: dict[str, list[str]]) -> dict[str, list[str]]:
    merged = dict(existing)
    if (manifest := _find_manifest(root, "Cargo.toml")) is not None:
        extra = ["--manifest-path", manifest] if manifest else []
        merged.setdefault("rust_check", ["cargo", "check", *extra])
        merged.setdefault("rust_test", ["cargo", "test", *extra])
    if (root / "go.mod").is_file():
        merged.setdefault("go_vet", ["go", "vet", "./..."])
        merged.setdefault("go_test", ["go", "test", "./..."])
    return merged


def _detect_generic_checks(root: Path) -> dict[str, list[str]]:
    if (root / "go.mod").is_file():
        return {"vet": ["go", "vet", "./..."], "tests": ["go", "test", "./..."]}
    if (manifest := _find_manifest(root, "Cargo.toml")) is not None:
        extra = ["--manifest-path", manifest] if manifest else []
        return {"check": ["cargo", "check", *extra], "tests": ["cargo", "test", *extra]}
    return {}


def detect_checks(root: Path, stack: Stack) -> dict[str, list[str]]:
    """Detect toolchain-appropriate default Tier 0 checks for a repository."""
    if stack == Stack.PYTHON:
        return _detect_companion_checks(root, _detect_python_checks(root))
    if stack == Stack.TS_NEXT:
        return _detect_companion_checks(root, _detect_js_checks(root))
    if stack == Stack.MIXED:
        py = _detect_python_checks(root)
        js = _detect_js_checks(root)
        mixed_checks: dict[str, list[str]] = {
            "py_lint": py["lint"],
            "py_tests": py["tests"],
        }
        if "lint" in js:
            mixed_checks["ts_lint"] = js["lint"]
        mixed_checks["ts_typecheck"] = js["typecheck"]
        mixed_checks["ts_tests"] = js["tests"]
        return _detect_companion_checks(root, mixed_checks)
    return _detect_generic_checks(root)


def available_checks(root: Path) -> dict[str, list[str]]:
    """Return allowlisted check commands for a repository (detected stack defaults + [checks])."""
    repo_cfg = load_repo_config(root)
    try:
        stack = load_state(root).project.stack
    except StateError:
        if (context_dir(root) / "config.toml").is_file():
            try:
                stack = Stack(repo_cfg.stack)
            except ValueError:
                stack = Stack.GENERIC
        else:  # uninitialized repo: detect from project files instead of defaulting to "mixed"
            stack = detect_stack(root)

    checks = detect_checks(root, stack)
    for name, argv in repo_cfg.checks.items():
        if argv:
            checks[name] = [str(part) for part in argv]
        else:
            checks.pop(name, None)
    return checks


_OUTPUT_BUDGET_TOKENS = 1500
_SMALL_OUTPUT_MAX_LINES = 60
_SMALL_OUTPUT_MAX_TOKENS = 400
_NOISY_PASS_MAX_CHARS = 200  # <= 50 tokens at ~4 chars/token
_PASS_SUMMARY_RE = re.compile(
    r"(?:"
    r"\b\d+\s+(?:passed|skipped|warnings?|xfailed|xpassed|deselected|files?\s+(?:already\s+formatted|left\s+unchanged))\b"
    r"|All checks passed"
    r"|test result:\s*ok"
    r"|Test Files\s+\d+\s+passed"
    r"|Ran \d+ tests? in \d"
    r"|^ok\s+\S+\s+\d"
    r")",
    re.IGNORECASE,
)


def _merge_notes(notes: list[str], extra: list[str]) -> None:
    for note in extra:
        if note not in notes:
            notes.append(note)


def _compress_failure(root: Path, combined: str, returncode: int, capture_path: str | None, notes: list[str]) -> str:
    """Verified LLM overlay ONLY (the deterministic skeleton is already in ``output``); '' when unavailable."""
    try:
        outcome = run_log_compression(
            root,
            combined,
            exit_code=returncode,
            prewritten_capture_path=capture_path,
            telemetry_kind="tier0",
        )
    except CompressorInputError as exc:
        _merge_notes(notes, [f"log compression skipped: {exc}"])
        return ""
    _merge_notes(notes, [*outcome.notes, *(f"overlay discarded ({w})" for w in outcome.fidelity_warnings)])
    if outcome.summary is None:
        return ""
    digest = render_log_brief(outcome.summary)  # type: ignore[arg-type]
    if outcome.budget_omissions:
        digest += "\n\n" + "\n".join(f"- {o}" for o in outcome.budget_omissions)
    return digest


def _extract_pass_summary_line(combined: str) -> str:
    lines = [line.strip() for line in combined.splitlines() if line.strip()]
    for line in reversed(lines[-20:]):
        cleaned = line.strip("=").strip()
        if _PASS_SUMMARY_RE.search(cleaned):
            return cleaned
    return ""


def _summarize_noisy_pass(name: str, combined: str, duration_ms: int, capture_path: str) -> str:
    """Collapse an oversized passing log to <= 50 tokens when a capture file exists."""
    label = name or "check"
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


def _build_output(
    root: Path,
    combined: str,
    returncode: int,
    *,
    name: str = "",
    duration_ms: int = 0,
) -> tuple[str, list[str], str | None]:
    """Return ``(output, notes, capture_path)``; writes at most one capture (failing or oversized runs only)."""
    if not combined:
        return "", [], None
    line_count = len(combined.splitlines())
    oversized = line_count > _SMALL_OUTPUT_MAX_LINES or estimate_tokens(combined) > _SMALL_OUTPUT_MAX_TOKENS
    capture_path: str | None = None
    cap_slice: CaptureSlice | None = None
    if (returncode != 0 or oversized) and context_dir(root).is_dir():
        capture_path, cap_slice = write_capture(root, kind="tier0", scrubbed_text=combined)
    if returncode != 0:
        output, notes = build_log_skeleton(
            combined, budget_tokens=_OUTPUT_BUDGET_TOKENS, capture_path=capture_path, capture_slice=cap_slice
        )
        return output, notes, capture_path
    if not oversized:
        return combined, [], None
    if capture_path is not None:
        return (
            _summarize_noisy_pass(name, combined, duration_ms, capture_path),
            [f"noisy pass collapsed ({line_count} lines omitted; full output captured)"],
            capture_path,
        )
    output, notes = truncate_log(combined, budget_tokens=_OUTPUT_BUDGET_TOKENS)
    return output, notes, None


def _record_verification(
    root: Path,
    name: str,
    returncode: int,
    duration_ms: int,
    *,
    capture_path: str | None = None,
    output: str = "",
) -> None:
    if telemetry_disabled() or not context_dir(root).is_dir():  # opt-out or uninitialized repos write no telemetry
        return
    record_tier0_run(root)
    try:
        data: dict[str, object] = {
            "check": name,
            "ok": returncode == 0,
            "returncode": returncode,
            "duration_ms": duration_ms,
            "ts": datetime.now(UTC).isoformat(),
        }
        if capture_path:
            data["capture_path"] = capture_path
        if returncode != 0 and output:
            excerpt = " ".join(output.splitlines())[:240].strip()
            if excerpt:
                data["excerpt"] = excerpt
        set_runtime_state(root, "last_verification", json.dumps(data))
    except Exception:
        pass


def _refresh_warm_fail_open(root: Path) -> None:
    if telemetry_disabled() or not (context_dir(root) / "SESSION_STATE.json").is_file():
        return
    try:
        from aiorch.state.warm_context import refresh_warm_context

        refresh_warm_context(root)
    except Exception:
        pass


def _record_tier0_savings(root: Path, combined: str, output: str, duration_ms: int) -> None:
    if telemetry_disabled() or not combined or not context_dir(root).is_dir():
        return
    raw_tokens = estimate_tokens(combined)
    emitted_tokens = estimate_tokens(output)
    if raw_tokens <= emitted_tokens:
        return
    record_run(
        root,
        RunMetrics(
            kind="tier0",
            model="deterministic",
            status="ok",
            input_est_tokens=raw_tokens,
            total_ms=duration_ms,
            mode="deterministic",
            fidelity_status="not_applicable",
            raw_est_tokens=raw_tokens,
            emitted_est_tokens=emitted_tokens,
            net_tokens_saved=raw_tokens - emitted_tokens,
        ),
    )


def run_check(root: Path, name: str, *, timeout: float = 300.0, compress_on_fail: bool = False) -> Tier0Result:
    """Execute one allowlisted Tier 0 command without shell interpolation."""
    checks = available_checks(root)
    argv = checks.get(name)
    if not argv:
        known = ", ".join(sorted(checks)) or "(none configured in .ai-context/config.toml [checks])"
        raise ValueError(f"Unknown check '{name}'. Available: {known}")

    resolved_exe = shutil.which(argv[0]) or argv[0]
    started = time.perf_counter()
    try:
        proc = subprocess.run(
            [resolved_exe, *argv[1:]],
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
    combined = normalize_newlines(scrub_secrets(strip_ansi(combined))).strip()
    output, notes, capture_path = _build_output(root, combined, returncode, name=name, duration_ms=duration_ms)
    _record_verification(root, name, returncode, duration_ms, capture_path=capture_path, output=output)
    digest = ""
    if returncode != 0 and compress_on_fail and combined:
        digest = _compress_failure(root, combined, returncode, capture_path, notes)
    else:
        _record_tier0_savings(root, combined, output, duration_ms)
    _refresh_warm_fail_open(root)
    return Tier0Result(
        name=name,
        command=argv,
        returncode=returncode,
        ok=(returncode == 0),
        duration_ms=duration_ms,
        output=output,
        compressed_digest=digest,
        notes=notes,
        capture_path=capture_path,
    )
