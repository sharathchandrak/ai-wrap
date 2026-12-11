"""Pure-stdlib fast lifecycle hooks for Antigravity, Claude Code, Cursor, and Codex CLI (D5-safe).

Deliberately avoids importing typer, rich, pydantic, or httpx so cold-start
execution outside `.ai-context/` repositories exits in milliseconds.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from aiorch.compress.filtering import scrub_secrets

_BRIEF_CHAR_CAP = 3200
_CLOSE_TAG_RE = re.compile(r"</ai-wrap-handoff\s*>", re.IGNORECASE)
_MANAGED_MARKER = "<!-- ai-wrap:managed -->"
_SHIM_CANDIDATES: tuple[tuple[str, bool], ...] = (
    (".claude/CLAUDE.local.md", False),
    (".cursor/rules/ai-wrap.mdc", False),
    (".clinerules/ai-wrap.md", True),
    (".github/copilot-instructions.md", False),
    ("AGENTS.md", False),
)


def _sanitize_text(text: str) -> str:
    cleaned = scrub_secrets(text)
    cleaned = _CLOSE_TAG_RE.sub("&lt;/ai-wrap-handoff&gt;", cleaned)
    return cleaned.replace(_MANAGED_MARKER, "[ai-wrap:managed]")


def find_context_root(start: Path) -> Path | None:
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


def _resolve_cwd(payload: dict) -> Path:
    raw = str(payload.get("cwd") or "").strip()
    if not raw:
        for key in ("workspacePaths", "workspace_roots"):
            workspaces = payload.get(key)
            if isinstance(workspaces, list):
                first = next((str(item).strip() for item in workspaces if str(item or "").strip()), "")
                if first:
                    raw = first
                    break
    if not raw:
        return Path.cwd()
    return Path(raw).expanduser()


def _read_last_verification(root: Path) -> str:
    db_file = root / ".ai-context" / "local" / "telemetry.db"
    if not db_file.is_file():
        return ""
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(f"{db_file.resolve().as_uri()}?mode=ro", uri=True, timeout=0.3)
        row = conn.execute("SELECT value FROM runtime_state WHERE key = 'last_verification'").fetchone()
    except (sqlite3.Error, OSError, ValueError):
        return ""
    finally:
        if conn is not None:
            conn.close()
    if not row or not row[0]:
        return ""
    try:
        data = json.loads(str(row[0]))
    except ValueError:
        return ""
    if not isinstance(data, dict):
        return ""
    outcome = "PASS" if data.get("ok") else "FAIL"
    ts = str(data.get("ts", ""))[:19]
    return (
        f"Last Tier 0 check: {data.get('check', '?')} {outcome} "
        f"(exit {data.get('returncode', '?')}, {data.get('duration_ms', 0)}ms, {ts}Z)"
    )


def _format_working_set(entries: object) -> str:
    if not isinstance(entries, list) or not entries:
        return ""
    lines: list[str] = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        rel = str(item.get("path", "")).strip()
        if not rel:
            continue
        purpose = str(item.get("purpose", "")).strip()
        lines.append(f"- {rel}" + (f" — {purpose}" if purpose else ""))
    return ("Active working set:\n" + "\n".join(lines)) if lines else ""


def _build_brief_parts(root: Path, state: dict) -> list[str]:
    proj = state.get("project") if isinstance(state.get("project"), dict) else {}
    parts = [f"Project: {proj.get('name', root.name)} ({proj.get('stack', 'generic')})"]
    for key, label in (("current_objective", "Objective"), ("next_action", "Immediate next action")):
        if val := str(state.get(key) or "").strip():
            parts.append(f"{label}: {val}")
    for key, label in (("guardrails", "Guardrails"), ("known_issues", "Known issues")):
        items = state.get(key)
        if isinstance(items, list) and items:
            parts.append(f"{label}:\n" + "\n".join(f"- {i}" for i in items))
    if ws := _format_working_set(state.get("active_working_set")):
        parts.append(ws)
    if ver := _read_last_verification(root):
        parts.append(ver)
    if brief := str(state.get("ai_brief") or "").strip():
        parts.append(f"Diff/Handoff brief:\n{brief}")
    return parts


def _format_session_brief(root: Path) -> tuple[str, bool]:
    """Return ``(brief, truncated)``; ``brief`` is empty when no usable state exists."""
    state_file = root / ".ai-context" / "SESSION_STATE.json"
    try:
        state = json.loads(state_file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return "", False
    if not isinstance(state, dict):
        return "", False
    body = _sanitize_text("\n\n".join(_build_brief_parts(root, state)))
    truncated = len(body) > _BRIEF_CHAR_CAP
    if truncated:
        body = body[:_BRIEF_CHAR_CAP] + "\n... (handoff truncated by ai-wrap)"
    return f'<ai-wrap-handoff source="HANDOFF.md" trust="repo-context">\n{body}\n</ai-wrap-handoff>', truncated


def _detect_format(payload: dict, fmt: str) -> str:
    if fmt in {"antigravity", "claude", "cursor", "codex"}:
        return fmt
    if "workspace_roots" in payload or payload.get("hook_event_name") in {"sessionStart", "stop"}:
        return "cursor"
    if "hook_event_name" in payload or "session_id" in payload:
        return "claude"
    return "antigravity"


_RECEIPT_FILE = "last_hook.json"
_RECEIPT_LOCK_BUDGET_S = 0.015
_RECEIPT_REPLACE_BUDGET_S = 0.010


@contextmanager
def _hook_receipt_lock(lock_path: Path):
    """Bounded non-blocking cross-process lock (<= ~15 ms); raises TimeoutError so callers fail open."""
    with open(lock_path, "a+b") as fh:
        fd = fh.fileno()
        deadline = time.monotonic() + _RECEIPT_LOCK_BUDGET_S
        while True:
            try:
                if os.name == "nt":
                    import msvcrt

                    fh.seek(0)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("hook receipt lock busy") from None
                time.sleep(0.003)
        try:
            yield
        finally:
            if os.name == "nt":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_UN)


def _load_receipt(path: Path) -> dict:
    try:
        existing = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return existing if isinstance(existing, dict) else {}


def _replace_with_budget(src: str, dst: Path) -> None:
    deadline = time.monotonic() + _RECEIPT_REPLACE_BUDGET_S
    while True:
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.002)


def _write_receipt(path: Path, payload: dict) -> None:
    tmp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=path.parent, prefix=".last_hook.", suffix=".tmp", delete=False
        ) as fh:
            fh.write(json.dumps(payload, indent=2))
            tmp_name = fh.name
        _replace_with_budget(tmp_name, path)
    except BaseException:
        if tmp_name is not None:
            try:
                Path(tmp_name).unlink(missing_ok=True)
            except OSError:
                pass
        raise


def _update_hook_receipt(root: Path, *, slot: Literal["session_start", "stop"], data: dict) -> None:
    """Non-clobbering ``last_hook.json`` receipt (pure stdlib, zero SQLite writes, always fail-open)."""
    try:
        context = root / ".ai-context"
        if not context.is_dir():
            return
        local = context / "local"
        local.mkdir(parents=True, exist_ok=True)
        target = local / _RECEIPT_FILE
        with _hook_receipt_lock(local / ".last_hook.lock"):
            receipt = _load_receipt(target)
            receipt["schema_version"] = 1
            receipt["ts"] = data.get("ts", "")
            receipt["event"] = slot
            receipt[slot] = data
            _write_receipt(target, receipt)
    except (OSError, TimeoutError, ValueError):
        pass


def handle_session_start(payload: dict, *, fmt: str = "auto") -> dict:
    """Inject compact `.ai-context/` handoff at session startup (0 LLM calls, 0 git calls)."""
    root = find_context_root(_resolve_cwd(payload))
    if root is None:
        return {}
    brief, truncated = _format_session_brief(root)
    if not brief:
        return {}
    resolved_fmt = _detect_format(payload, fmt)
    _update_hook_receipt(
        root,
        slot="session_start",
        data={
            "ts": datetime.now(UTC).isoformat(),
            "format": resolved_fmt,
            "injected_chars": len(brief),
            "truncated": truncated,
        },
    )
    if resolved_fmt == "cursor":
        return {"additional_context": brief}
    if resolved_fmt in {"claude", "codex"}:
        return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": brief}}
    return {"injectSteps": [{"systemMessage": {"systemMessage": brief}}]}


def _managed_shim_paths(root: Path) -> list[Path]:
    found: list[Path] = []
    legacy_cline = (root / ".clinerules").is_file()
    for rel, is_cline in _SHIM_CANDIDATES:
        if is_cline and legacy_cline:
            continue
        target = root / rel
        if not target.is_file():
            continue
        try:
            if _MANAGED_MARKER in target.read_text(encoding="utf-8", errors="replace"):
                found.append(target)
        except OSError:
            continue
    return found


def _run_git_ro(root: Path, args: list[str]) -> str | None:
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
    try:
        proc = subprocess.run(
            ["git", "--no-optional-locks", *args],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout if proc.returncode == 0 else None


def _git_drifted(root: Path, state: dict) -> bool:
    head = _run_git_ro(root, ["rev-parse", "HEAD"])
    if head is not None and head.strip() != (state.get("head_sha") or ""):
        return True
    status = _run_git_ro(root, ["status", "--porcelain=v1", "-z"])
    if status is None:
        return False
    live_paths = sorted(entry for entry in status.split("\0") if len(entry) >= 4)
    saved = state.get("working_tree_changes")
    saved_entries = [
        f"{item.get('status', '  ')} {item.get('path', '')}" for item in (saved or []) if isinstance(item, dict)
    ]
    return live_paths != sorted(saved_entries)


def _maybe_refresh_shims(root: Path) -> bool:
    """Refresh gitignored IDE shims when git state drifted; True only if shims were actually refreshed."""
    if not _managed_shim_paths(root):
        return False
    try:
        state = json.loads((root / ".ai-context" / "SESSION_STATE.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    if not isinstance(state, dict) or not _git_drifted(root, state):
        return False
    from aiorch.state.ide_sync import refresh_existing_shims

    return bool(refresh_existing_shims(root))


def handle_stop(payload: dict, *, fmt: str = "auto") -> dict:
    """Deterministic Stop hook: refresh existing gitignored IDE shims if git state drifted; record a receipt."""
    loop_count = payload.get("loop_count")
    if (
        payload.get("stop_hook_active")
        or payload.get("continuationActive")
        or (isinstance(loop_count, int) and not isinstance(loop_count, bool) and loop_count > 0)
    ):
        return {}
    root = find_context_root(_resolve_cwd(payload))
    if root is None:
        return {}
    refreshed = _maybe_refresh_shims(root)
    _update_hook_receipt(
        root,
        slot="stop",
        data={
            "ts": datetime.now(UTC).isoformat(),
            "format": _detect_format(payload, fmt),
            "shims_refreshed": refreshed,
        },
    )
    return {}


def _log_hook_error(payload: dict, exc: Exception) -> None:
    root = find_context_root(_resolve_cwd(payload))
    if root is None:
        return
    log_path = root / ".ai-context" / "local" / "logs" / "hooks.log"
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        line = f"[{datetime.now(UTC).isoformat()}] {type(exc).__name__}: {exc}\n"
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(line)
    except OSError:
        pass


def _parse_stdin_json() -> dict:
    if sys.stdin.isatty():
        return {}
    raw = sys.stdin.read().lstrip("\ufeff").strip()
    if not raw:
        return {}
    try:
        loaded = json.loads(raw)
        return loaded if isinstance(loaded, dict) else {}
    except ValueError:
        return {}


def run_hook_cli(argv: list[str] | None = None) -> int:
    """Execute a lifecycle hook command. Always emits valid JSON and exits 0 (fail-open)."""
    parser = argparse.ArgumentParser(prog="ai-wrap hook-event", add_help=True)
    parser.add_argument("event", choices=["session-start", "stop"])
    parser.add_argument("--format", choices=["auto", "antigravity", "claude", "cursor", "codex"], default="auto")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0) if exc.code == 0 else 0

    payload: dict = {}
    try:
        payload = _parse_stdin_json()
        if args.event == "session-start":
            out = handle_session_start(payload, fmt=args.format)
        else:
            out = handle_stop(payload, fmt=args.format)
        print(json.dumps(out))
    except Exception as exc:
        _log_hook_error(payload, exc)
        print("{}")
    return 0


if __name__ == "__main__":
    raise SystemExit(run_hook_cli(sys.argv[1:]))
