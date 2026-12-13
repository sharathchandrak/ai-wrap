"""Pure-stdlib fast lifecycle hooks for Antigravity, Claude Code, Cursor, and Codex CLI (D5-safe).

Deliberately avoids importing typer, rich, pydantic, or httpx so cold-start
execution outside `.ai-context/` repositories exits in milliseconds.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from aiorch.compress.filtering import (
    normalize_path,
    read_git_head_sha,
    scrub_secrets,
    shared_context_root,
    warm_head_matches,
)

_BRIEF_CHAR_CAP = 3200
_WARM_CHAR_CAP = 2800
_WARM_TRUNCATION_SUFFIX = "\n... (warm truncated)"
_MAX_WARM_DIRTY_FILES = 40
_AUTO_STATE_PATHS = frozenset({".ai-context/HANDOFF.md", ".ai-context/SESSION_STATE.json"})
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
    db_file = shared_context_root(root) / ".ai-context" / "local" / "telemetry.db"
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
    line = (
        f"Last Tier 0 check: {data.get('check', '?')} {outcome} "
        f"(exit {data.get('returncode', '?')}, {data.get('duration_ms', 0)}ms, {ts}Z)"
    )
    if cap := str(data.get("capture_path") or "").strip():
        line += f" | capture: {cap}"
    if exc := " ".join(str(data.get("excerpt") or "").split()):
        line += f" | excerpt: {exc[:240]}"
    return line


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


def _load_json_dict(path: Path) -> dict | None:
    try:
        loaded = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return loaded if isinstance(loaded, dict) else None


def _dirty_entry_drifted(root: Path, item: object) -> bool:
    if not isinstance(item, dict):
        return True
    rel = str(item.get("path") or "").strip()
    if not rel:
        return True
    try:
        st = os.stat(root / rel)
    except (OSError, ValueError):
        return True
    return not stat.S_ISREG(st.st_mode) or st.st_mtime_ns != item.get("mtime_ns") or st.st_size != item.get("size")


def _warm_entries_drifted(root: Path, raw_entries: object, *, allow_missing: bool) -> bool:
    if raw_entries is None:
        return not allow_missing
    if not isinstance(raw_entries, list):
        return True
    return any(_dirty_entry_drifted(root, item) for item in raw_entries)


def _warm_is_stale(root: Path, state: dict, warm: dict) -> bool:
    expected_sha = read_git_head_sha(root) or str(state.get("head_sha") or "")
    if not warm_head_matches(root, str(warm.get("head_sha") or ""), expected_sha):
        return True
    if _warm_entries_drifted(root, warm.get("dirty_files"), allow_missing=False):
        return True
    return _warm_entries_drifted(root, warm.get("watched_files"), allow_missing=True)


def _clip_warm_text(text: str, max_chars: int) -> str:
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    if max_chars <= len(_WARM_TRUNCATION_SUFFIX):
        return _WARM_TRUNCATION_SUFFIX.lstrip("\n")[:max_chars]
    budget = max_chars - len(_WARM_TRUNCATION_SUFFIX)
    kept: list[str] = []
    used = 0
    for line in text.splitlines():
        add_len = len(line) + (1 if kept else 0)
        if used + add_len > budget:
            break
        kept.append(line)
        used += add_len
    if not kept:
        return text[:budget].rstrip() + _WARM_TRUNCATION_SUFFIX
    return "\n".join(kept) + _WARM_TRUNCATION_SUFFIX


def _format_warm_topics(topics: object) -> str:
    if not isinstance(topics, list):
        return ""
    lines = [
        f"- #{t['id']}: {t['question']}"
        for t in topics
        if isinstance(t, dict) and "id" in t and str(t.get("question") or "").strip()
    ]
    return ("Warm Q&A cache topics:\n" + "\n".join(lines)) if lines else ""


def _format_warm_section(root: Path, state: dict) -> str:
    warm = _load_json_dict(root / ".ai-context" / "local" / "warm_context.json")
    if warm is None:
        return ""
    stale = _warm_is_stale(root, state, warm)
    sections: list[str] = []
    if hot_symbols := str(warm.get("hot_symbols") or "").strip():
        sections.append(f"Hot symbols:\n{hot_symbols}")
    if diff_skeleton := str(warm.get("diff_skeleton") or "").strip():
        sections.append(f"Uncommitted diff skeleton:\n{diff_skeleton}")
    if topic_block := _format_warm_topics(warm.get("cached_qa_topics")):
        sections.append(topic_block)
    if not sections:
        return ""
    header = "Warm mid-feature context:"
    if stale:
        header = f"{header}\n[stale warm snapshot \u2014 verify lines]"
    full = "\n\n".join([header, *sections]) if sections else header
    return _clip_warm_text(_sanitize_text(full), _WARM_CHAR_CAP)


def _format_session_brief(root: Path) -> tuple[str, bool]:
    """Return ``(brief, truncated)``; ``brief`` is empty when no usable state exists."""
    state = _load_json_dict(root / ".ai-context" / "SESSION_STATE.json")
    if state is None:
        return "", False
    human_body = _sanitize_text("\n\n".join(_build_brief_parts(root, state)))
    truncated = len(human_body) > _BRIEF_CHAR_CAP
    if truncated:
        human_body = human_body[:_BRIEF_CHAR_CAP] + "\n... (handoff truncated by ai-wrap)"
    warm_body = _format_warm_section(root, state)
    body = "\n\n".join(part for part in (human_body, warm_body) if part)
    return f'<ai-wrap-handoff source="HANDOFF.md" trust="repo-context">\n{body}\n</ai-wrap-handoff>', truncated


def _detect_format(payload: dict, fmt: str) -> str:
    if fmt in {"antigravity", "claude", "cursor", "codex"}:
        return fmt
    if "workspace_roots" in payload or payload.get("hook_event_name") in {"sessionStart", "stop"}:
        return "cursor"
    if "toolCall" in payload:
        return "antigravity"
    if "hook_event_name" in payload or "session_id" in payload or "tool_name" in payload or "tool_input" in payload:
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


def _parse_porcelain_changes(status_out: str) -> list[tuple[str, str]]:
    changes: list[tuple[str, str]] = []
    entries = status_out.split("\0")
    i = 0
    while i < len(entries):
        entry = entries[i]
        if len(entry) >= 4:
            status, raw_path = entry[:2], entry[3:]
            if raw_path.replace("\\", "/") not in _AUTO_STATE_PATHS:
                changes.append((status, normalize_path(raw_path, case_fold=False)))
            if "R" in status or "C" in status:
                i += 1
        i += 1
    return changes


def _dirty_stats(root: Path, sorted_changes: list[tuple[str, str]]) -> list[tuple[str, int, int]]:
    stats: list[tuple[str, int, int]] = []
    for status, norm_path in sorted_changes[:_MAX_WARM_DIRTY_FILES]:
        if "D" in status or not norm_path:
            continue
        try:
            st = os.stat(root / norm_path)
        except (OSError, ValueError):
            continue
        if stat.S_ISREG(st.st_mode):
            stats.append((norm_path, st.st_mtime_ns, st.st_size))
    return stats


def _live_dirty_fingerprint(root: Path) -> tuple[str, str] | None:
    status_out = _run_git_ro(root, ["status", "--porcelain=v1", "-z"])
    if status_out is None:
        return None
    head_out = _run_git_ro(root, ["rev-parse", "HEAD"])
    head_sha = head_out.strip() if head_out is not None else ""
    sorted_changes = sorted(_parse_porcelain_changes(status_out), key=lambda item: (item[1], item[0]))
    stats = _dirty_stats(root, sorted_changes)
    digest_payload = {
        "status": [[status, norm_path] for status, norm_path in sorted_changes],
        "stats": [[path, mtime_ns, size] for path, mtime_ns, size in stats],
    }
    dirty_hash = hashlib.sha256(json.dumps(digest_payload, separators=(",", ":")).encode("utf-8")).hexdigest()
    return head_sha, dirty_hash


def _maybe_refresh_warm_context(root: Path) -> bool:
    """Refresh warm_context.json lazily only when git HEAD or dirty file fingerprints drifted."""
    live = _live_dirty_fingerprint(root)
    if live is None:
        return False
    head_sha, dirty_hash = live
    warm = _load_json_dict(root / ".ai-context" / "local" / "warm_context.json")
    if (
        warm is not None
        and warm.get("schema_version") == 1
        and str(warm.get("head_sha") or "") == head_sha
        and str(warm.get("dirty_hash") or "") == dirty_hash
    ):
        return False
    try:
        from aiorch.state.warm_context import refresh_warm_context

        return refresh_warm_context(root) is not None
    except Exception:
        return False


def _maybe_refresh_shims(root: Path) -> bool:
    """Refresh gitignored IDE shims when git state drifted; True only if shims were actually refreshed."""
    if not _managed_shim_paths(root):
        return False
    state = _load_json_dict(root / ".ai-context" / "SESSION_STATE.json")
    if state is None or not _git_drifted(root, state):
        return False
    from aiorch.state.ide_sync import refresh_existing_shims

    return bool(refresh_existing_shims(root))


def handle_stop(payload: dict, *, fmt: str = "auto") -> dict:
    """Deterministic Stop hook: refresh warm context and existing managed shims on drift; record a receipt."""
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
    _maybe_refresh_warm_context(root)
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


_SHELL_METACHAR_SET = frozenset("\n\r\x00&|$%><;`^#")
_BANNED_SHELL_FLAGS = frozenset(
    {
        "--ext-diff",
        "--output",
        "--output-file",
        "--no-index",
        "-exec",
        "--exec",
        "--exec-path",
        "--upload-pack",
        "--receive-pack",
        "--fix",
        "--fix-only",
        "--unsafe-fixes",
        "--add-noqa",
        "--add-ignore",
        "--cache-dir",
        "--apply",
        "--delete",
        "--force",
        "--config",
        "--config-file",
        "--config-env",
        "--override-ini",
        "--write",
        "--o",
        "--c",
    }
)
_GIT_SAFE_PRE_FLAGS = frozenset(
    {
        "--no-pager",
        "--no-optional-locks",
        "--literal-pathspecs",
        "--glob-pathspecs",
        "--noglob-pathspecs",
        "--icase-pathspecs",
    }
)
_UV_SAFE_RUN_FLAGS = frozenset({"--offline", "--frozen", "--no-sync", "--locked", "-q", "--quiet"})
_NPX_SAFE_PRE_FLAGS = frozenset({"--no", "--no-install"})
_ESLINT_UNSAFE_FLAGS = frozenset({"--init", "--fix-type", "--stdin", "--print-config"})
_JS_PKG_VALUE_PRE_FLAGS = frozenset({"-w", "--workspace", "--prefix", "-C", "--filter"})
_JS_PKG_BOOL_PRE_FLAGS = frozenset({"--workspaces", "-ws"})
_JS_PKG_EQ_PRE_PREFIXES = ("--workspace=", "--prefix=", "--filter=")


def _extract_shell_command(payload: dict, resolved_fmt: str) -> str | None:
    if not isinstance(payload, dict):
        return None
    if resolved_fmt == "antigravity":
        tc = payload.get("toolCall")
        if not isinstance(tc, dict) or tc.get("name") not in (None, "", "run_command"):
            return None
        args, key = tc.get("args"), "CommandLine"
    elif resolved_fmt == "claude" and payload.get("tool_name") in (None, "", "Bash"):
        args, key = payload.get("tool_input"), "command"
    else:
        return None
    return args.get(key) if isinstance(args, dict) and isinstance(args.get(key), str) else None


def _has_ambiguous_quotes_or_parens(raw_cmd: str) -> bool:
    quote: str | None = None
    for ch in raw_cmd:
        if quote is None:
            if ch in "(){}":
                return True
            if ch in ('"', "'"):
                quote = ch
        elif ch == quote:
            quote = None
        elif quote == "'" and ch == '"':
            return True
    return quote is not None


def _has_shell_metachars(raw_cmd: str) -> bool:
    if not isinstance(raw_cmd, str) or not raw_cmd.strip():
        return True
    if any(ch in _SHELL_METACHAR_SET or (ch != "\t" and (ord(ch) < 32 or ord(ch) == 127)) for ch in raw_cmd):
        return True
    if '\\"' in raw_cmd or "\\'" in raw_cmd or raw_cmd.rstrip().endswith("\\"):
        return True
    if "AI_WRAP_RAW=1" in raw_cmd:
        return True
    return _has_ambiguous_quotes_or_parens(raw_cmd)


def _tokenize_shell_command(raw_cmd: str) -> tuple[list[str], list[str]] | None:
    try:
        tokens = shlex.split(raw_cmd, posix=True)
        raw_tokens = shlex.split(raw_cmd, posix=False)
    except ValueError:
        return None
    return (tokens, raw_tokens) if tokens and raw_tokens else None


def _is_clean_bare_token(tok: str) -> bool:
    return bool(tok) and not any(ch in tok for ch in "/\\:\"'")


def _is_clean_word(tok: str) -> bool:
    return bool(tok) and not any(ch in tok for ch in "\\\"'")


def _strip_win_ext(name: str) -> str:
    return name[:-4] if name.endswith((".exe", ".cmd", ".ps1", ".bat")) else name


def _is_banned_flag(tok: str, *, is_go: bool) -> bool:
    if tok in _BANNED_SHELL_FLAGS or any(tok.startswith(f"{flag}=") for flag in _BANNED_SHELL_FLAGS):
        return True
    if tok == "-o" or tok.startswith("-o"):
        return True
    if tok == "-c" or tok.startswith("-c="):
        return True
    return not is_go and tok.startswith("-c")


def _has_any_banned_flag(tokens: list[str], raw_tokens: list[str], *, is_go: bool) -> bool:
    if any(_is_banned_flag(tok, is_go=is_go) for tok in tokens):
        return True
    return any(_is_banned_flag(tok.strip("\"'"), is_go=is_go) for tok in raw_tokens)


def _is_already_wrapped(cmd: str, tokens: list[str]) -> bool:
    if cmd == "ai-wrap" or "aiorch.entrypoint" in tokens or "aiorch.hooks" in tokens:
        return True
    return cmd.startswith("python") and len(tokens) >= 3 and tokens[1] == "-m" and tokens[2].startswith("aiorch")


def _classify_git(args: list[str], raw_args: list[str]) -> Literal["readonly"] | None:
    for idx, tok in enumerate(args):
        raw_tok = raw_args[idx] if idx < len(raw_args) else tok
        if not _is_clean_word(raw_tok):
            return None
        if tok.startswith("-"):
            if tok not in _GIT_SAFE_PRE_FLAGS:
                return None
            continue
        return "readonly" if tok in {"status", "diff", "log"} else None
    return None


def _pre_double_dash(args: list[str]) -> list[str]:
    return args[: args.index("--")] if "--" in args else args


def _has_ruff_unsafe_flag(args: list[str], raw_args: list[str]) -> bool:
    for tok in (*args, *(t.strip("\"'") for t in raw_args)):
        if tok in {"--watch", "-w"} or tok.startswith("--watch="):
            return True
        if tok.startswith("-") and not tok.startswith("--") and any(ch in tok[1:] for ch in ("o", "w")):
            return True
    return False


def _classify_ruff(args: list[str], raw_args: list[str]) -> Literal["readonly"] | None:
    if not args or not raw_args or not _is_clean_word(raw_args[0]):
        return None
    if _has_ruff_unsafe_flag(args, raw_args):
        return None
    if args[0] == "check":
        return "readonly"
    if args[0] == "format" and "--check" in _pre_double_dash(args[1:]) and "--check" in _pre_double_dash(raw_args[1:]):
        return "readonly"
    return None


def _has_ui_flag(args: list[str], raw_args: list[str]) -> bool:
    for tok in (*args, *(t.strip("\"'") for t in raw_args)):
        if tok == "--ui" or tok.startswith("--ui="):
            return True
    return False


def _has_vitest_unsafe_flag(args: list[str], raw_args: list[str]) -> bool:
    return _has_watch_flag(args, raw_args) or _has_ui_flag(args, raw_args)


def _classify_vitest(args: list[str], raw_args: list[str]) -> Literal["test"] | None:
    if not args or not raw_args or _has_vitest_unsafe_flag(args, raw_args):
        return None
    if args[0] in {"watch", "dev", "bench", "init"}:
        return None
    if args[0] == "run":
        return "test" if _is_clean_word(raw_args[0]) else None
    if "--run" in _pre_double_dash(args) and "--run" in _pre_double_dash(raw_args):
        return "test"
    return None


def _skip_uv_safe_flags(args: list[str], raw_args: list[str], idx: int) -> int:
    while idx < len(args) and idx < len(raw_args) and args[idx] in _UV_SAFE_RUN_FLAGS and _is_clean_word(raw_args[idx]):
        idx += 1
    return idx


def _has_watch_flag(args: list[str], raw_args: list[str], *, include_watch_all: bool = False) -> bool:
    for tok in (*args, *(t.strip("\"'") for t in raw_args)):
        if tok in {"--watch", "-w"} or tok.startswith("--watch="):
            return True
        if include_watch_all and (tok == "--watchAll" or tok.startswith("--watchAll=")):
            return True
    return False


def _classify_python(args: list[str], raw_args: list[str]) -> Literal["readonly", "test"] | None:
    if len(args) < 2 or len(raw_args) < 2 or args[0] != "-m":
        return None
    if not _is_clean_word(raw_args[0]) or not _is_clean_bare_token(raw_args[1]):
        return None
    mod = args[1].lower()
    if mod in {"pytest", "mypy", "unittest"}:
        return "test"
    if mod == "ruff":
        return _classify_ruff(args[2:], raw_args[2:])
    return None


def _skip_js_pkg_pre_flags(args: list[str], raw_args: list[str]) -> int | None:
    idx = 0
    limit = min(len(args), len(raw_args))
    while idx < limit:
        tok = args[idx]
        if not _is_clean_word(raw_args[idx]):
            return None
        if tok in _JS_PKG_VALUE_PRE_FLAGS:
            if idx + 1 >= limit or not _is_clean_word(raw_args[idx + 1]) or args[idx + 1].startswith("-"):
                return None
            idx += 2
            continue
        if tok in _JS_PKG_BOOL_PRE_FLAGS or tok.startswith(_JS_PKG_EQ_PRE_PREFIXES):
            idx += 1
            continue
        break
    return idx


def _classify_js_pkg_runner(args: list[str], raw_args: list[str]) -> Literal["test"] | None:
    start = _skip_js_pkg_pre_flags(args, raw_args)
    if start is None:
        return None
    rest_args = args[start:]
    rest_raw = raw_args[start:]
    if not rest_args or not rest_raw or not _is_clean_word(rest_raw[0]):
        return None
    if _has_watch_flag(rest_args, rest_raw, include_watch_all=True) or _has_ui_flag(rest_args, rest_raw):
        return None
    if rest_args[0] == "test":
        return "test"
    if rest_args[0] == "run" and len(rest_args) >= 2 and len(rest_raw) >= 2:
        if _is_clean_bare_token(rest_raw[1]) and rest_args[1] in {"test", "lint", "typecheck", "check"}:
            return "test"
    return None


def _classify_cargo(args: list[str], raw_args: list[str]) -> Literal["test"] | None:
    if args and raw_args and args[0] in {"test", "check", "clippy"} and _is_clean_word(raw_args[0]):
        return "test"
    return None


def _classify_go(args: list[str], raw_args: list[str]) -> Literal["test"] | None:
    if args and raw_args and args[0] in {"test", "vet"} and _is_clean_word(raw_args[0]):
        return "test"
    return None


def _classify_tsc(args: list[str], raw_args: list[str]) -> Literal["test"] | None:
    if _has_watch_flag(args, raw_args):
        return None
    if "--noEmit" in _pre_double_dash(args) and "--noEmit" in _pre_double_dash(raw_args):
        return "test"
    return None


def _classify_jest(args: list[str], raw_args: list[str]) -> Literal["test"] | None:
    return None if _has_watch_flag(args, raw_args, include_watch_all=True) else "test"


def _classify_pyright(args: list[str], raw_args: list[str]) -> Literal["test"] | None:
    return None if _has_watch_flag(args, raw_args) else "test"


def _classify_eslint(args: list[str], raw_args: list[str]) -> Literal["test"] | None:
    if _has_watch_flag(args, raw_args):
        return None
    for tok in (*args, *(t.strip("\"'") for t in raw_args)):
        if tok in _ESLINT_UNSAFE_FLAGS or tok.startswith("--fix-type="):
            return None
    return "test"


def _classify_npx(args: list[str], raw_args: list[str]) -> Literal["test"] | None:
    idx = 0
    limit = min(len(args), len(raw_args))
    while idx < limit and args[idx] in _NPX_SAFE_PRE_FLAGS and _is_clean_word(raw_args[idx]):
        idx += 1
    if idx >= len(args) or idx >= len(raw_args) or not _is_clean_bare_token(raw_args[idx]):
        return None
    runner = _strip_win_ext(args[idx].lower())
    sub_handlers = {
        "tsc": _classify_tsc,
        "vitest": _classify_vitest,
        "jest": _classify_jest,
        "eslint": _classify_eslint,
        "pyright": _classify_pyright,
    }
    handler = sub_handlers.get(runner)
    return handler(args[idx + 1 :], raw_args[idx + 1 :]) if handler is not None else None


def _classify_uv(args: list[str], raw_args: list[str]) -> Literal["readonly", "test"] | None:
    idx = _skip_uv_safe_flags(args, raw_args, 0)
    if idx >= len(args) or idx >= len(raw_args) or args[idx] != "run" or not _is_clean_word(raw_args[idx]):
        return None
    idx = _skip_uv_safe_flags(args, raw_args, idx + 1)
    if idx >= len(args) or idx >= len(raw_args) or not _is_clean_bare_token(raw_args[idx]):
        return None
    runner = _strip_win_ext(args[idx].lower())
    if runner in {"pytest", "mypy", "pyright"}:
        return "test"
    if runner == "ruff":
        return _classify_ruff(args[idx + 1 :], raw_args[idx + 1 :])
    return None


def _classify_shell_command(tokens: list[str], raw_tokens: list[str]) -> Literal["readonly", "test"] | None:
    if not tokens or not raw_tokens or not _is_clean_bare_token(raw_tokens[0]):
        return None
    cmd = _strip_win_ext(tokens[0].lower())
    if _is_already_wrapped(cmd, tokens):
        return None
    if _has_any_banned_flag(tokens[1:], raw_tokens[1:], is_go=(cmd == "go")):
        return None
    if cmd in {"pytest", "mypy"}:
        return "test"
    if cmd.startswith("python"):
        return _classify_python(tokens[1:], raw_tokens[1:])
    handlers = {
        "git": _classify_git,
        "ruff": _classify_ruff,
        "uv": _classify_uv,
        "vitest": _classify_vitest,
        "npm": _classify_js_pkg_runner,
        "pnpm": _classify_js_pkg_runner,
        "npx": _classify_npx,
        "pnpx": _classify_npx,
        "eslint": _classify_eslint,
        "cargo": _classify_cargo,
        "go": _classify_go,
        "tsc": _classify_tsc,
        "jest": _classify_jest,
        "pyright": _classify_pyright,
    }
    handler = handlers.get(cmd)
    return handler(tokens[1:], raw_tokens[1:]) if handler is not None else None


def _resolve_run_prefix() -> str:
    """Resolve `ai-wrap` on PATH or fallback to frozen exe / `python -m aiorch.entrypoint`."""
    if exe := shutil.which("ai-wrap"):
        if not any(ch.isspace() for ch in exe):
            return "ai-wrap"
        return f'"{exe}"' if os.name == "nt" else shlex.quote(exe)
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"' if os.name == "nt" else shlex.quote(sys.executable)
    return f'"{sys.executable}" -m aiorch.entrypoint'


def _pre_tool_passthrough(resolved_fmt: str) -> dict:
    """No-op PreToolUse passthrough: Antigravity requires decision='allow' (no objection), Claude uses {}."""
    return {"decision": "allow"} if resolved_fmt == "antigravity" else {}


def _build_pre_tool_response(resolved_fmt: str, tier: Literal["readonly", "test"], rewritten: str) -> dict:
    if resolved_fmt == "antigravity":
        return {"decision": "allow" if tier == "readonly" else "ask", "overwrite": {"CommandLine": rewritten}}
    hook_out: dict[str, object] = {"hookEventName": "PreToolUse", "updatedInput": {"command": rewritten}}
    if tier == "readonly":
        hook_out["permissionDecision"] = "allow"
    return {"hookSpecificOutput": hook_out}


def handle_pre_tool(payload: dict, *, fmt: str = "auto") -> dict:
    """Rewrite strictly allowlisted shell calls to `ai-wrap run -- <cmd>` (split allow/ask, zero SQLite/receipts)."""
    resolved_fmt = (
        _detect_format(payload, fmt)
        if isinstance(payload, dict)
        else ("antigravity" if fmt in {"auto", "antigravity"} else fmt)
    )
    passthrough = _pre_tool_passthrough(resolved_fmt)
    raw_cmd = _extract_shell_command(payload, resolved_fmt)
    if raw_cmd is None or _has_shell_metachars(raw_cmd):
        return passthrough
    cleaned_cmd = raw_cmd.strip()
    tokenized = _tokenize_shell_command(cleaned_cmd)
    if tokenized is None:
        return passthrough
    tokens, raw_tokens = tokenized
    tier = _classify_shell_command(tokens, raw_tokens)
    if tier is None:
        return passthrough
    rewritten = f"{_resolve_run_prefix()} run -- {cleaned_cmd}"
    return _build_pre_tool_response(resolved_fmt, tier, rewritten)


def run_hook_cli(argv: list[str] | None = None) -> int:
    """Execute a lifecycle hook command. Always emits valid JSON and exits 0 (fail-open)."""
    parser = argparse.ArgumentParser(prog="ai-wrap hook-event", add_help=True)
    parser.add_argument("event", choices=["session-start", "stop", "pre-tool"])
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
        elif args.event == "stop":
            out = handle_stop(payload, fmt=args.format)
        else:
            out = handle_pre_tool(payload, fmt=args.format)
        print(json.dumps(out))
    except Exception as exc:
        _log_hook_error(payload, exc)
        if args.event == "pre-tool":
            safe_payload = payload if isinstance(payload, dict) else {}
            print(json.dumps(_pre_tool_passthrough(_detect_format(safe_payload, args.format))))
        else:
            print("{}")
    return 0


if __name__ == "__main__":
    raise SystemExit(run_hook_cli(sys.argv[1:]))
