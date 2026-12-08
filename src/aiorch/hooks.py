"""Pure-stdlib fast lifecycle hooks for Antigravity IDE and Claude Code (D5-safe).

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
from datetime import UTC, datetime
from pathlib import Path

from aiorch.compress.filtering import scrub_secrets

_BRIEF_CHAR_CAP = 3200
_CLOSE_TAG_RE = re.compile(r"</ai-wrap-handoff\s*>", re.IGNORECASE)
_MANAGED_MARKER = "<!-- ai-wrap:managed -->"
_SHIM_CANDIDATES: tuple[tuple[str, bool], ...] = (
    (".claude/CLAUDE.local.md", False),
    (".cursor/rules/ai-wrap.mdc", False),
    (".clinerules/ai-wrap.md", True),
    (".github/copilot-instructions.md", False),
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
        workspaces = payload.get("workspacePaths")
        if isinstance(workspaces, list) and workspaces:
            raw = str(workspaces[0] or "").strip()
    if not raw:
        return Path.cwd()
    return Path(raw).expanduser()


def _read_last_verification(root: Path) -> str:
    db_file = root / ".ai-context" / "local" / "telemetry.db"
    if not db_file.is_file():
        return ""
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True, timeout=0.3)
        row = conn.execute("SELECT value FROM runtime_state WHERE key = 'last_verification'").fetchone()
    except sqlite3.Error:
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


def _format_session_brief(root: Path) -> str:
    state_file = root / ".ai-context" / "SESSION_STATE.json"
    try:
        state = json.loads(state_file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return ""
    if not isinstance(state, dict):
        return ""
    body = _sanitize_text("\n\n".join(_build_brief_parts(root, state)))
    if len(body) > _BRIEF_CHAR_CAP:
        body = body[:_BRIEF_CHAR_CAP] + "\n... (handoff truncated by ai-wrap)"
    return f'<ai-wrap-handoff source="HANDOFF.md" trust="repo-context">\n{body}\n</ai-wrap-handoff>'


def _detect_format(payload: dict, fmt: str) -> str:
    if fmt in {"antigravity", "claude"}:
        return fmt
    if "hook_event_name" in payload or "session_id" in payload:
        return "claude"
    return "antigravity"


def handle_session_start(payload: dict, *, fmt: str = "auto") -> dict:
    """Inject compact `.ai-context/` handoff at session startup (0 LLM calls, 0 git calls)."""
    root = find_context_root(_resolve_cwd(payload))
    if root is None:
        return {}
    brief = _format_session_brief(root)
    if not brief:
        return {}
    if _detect_format(payload, fmt) == "claude":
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
        f"{item.get('status', '  ')} {item.get('path', '')}"
        for item in (saved or [])
        if isinstance(item, dict)
    ]
    return live_paths != sorted(saved_entries)


def handle_stop(payload: dict) -> dict:
    """Deterministic Stop hook: refresh existing gitignored IDE shims if git state drifted."""
    if payload.get("stop_hook_active") or payload.get("continuationActive"):
        return {}
    root = find_context_root(_resolve_cwd(payload))
    if root is None or not _managed_shim_paths(root):
        return {}
    try:
        state = json.loads((root / ".ai-context" / "SESSION_STATE.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    if isinstance(state, dict) and _git_drifted(root, state):
        from aiorch.state.ide_sync import refresh_existing_shims

        refresh_existing_shims(root)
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
    parser.add_argument("--format", choices=["auto", "antigravity", "claude"], default="auto")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0) if exc.code == 0 else 0

    payload: dict = {}
    try:
        payload = _parse_stdin_json()
        out = handle_session_start(payload, fmt=args.format) if args.event == "session-start" else handle_stop(payload)
        print(json.dumps(out))
    except Exception as exc:
        _log_hook_error(payload, exc)
        print("{}")
    return 0


if __name__ == "__main__":
    raise SystemExit(run_hook_cli(sys.argv[1:]))
