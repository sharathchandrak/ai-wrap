"""Shared MCP server command resolver + per-IDE config merging that changes only ai-wrap's own entries (D5-safe)."""

from __future__ import annotations

import copy
import importlib.resources
import json
import os
import re
import shutil
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

import aiorch
from aiorch.config import atomic_write_text

_IDE_SCHEMAS: dict[str, tuple[str, bool, bool]] = {
    "vscode": ("servers", True, True),
    "antigravity": ("mcpServers", False, False),
    "cursor": ("mcpServers", False, False),
    "claude_code": ("mcpServers", False, False),
    "cline": ("mcpServers", False, False),
}


def supports_mcp_wiring(ide_id: str) -> bool:
    """Return True if ``ide_id`` supports JSON MCP server config wiring."""
    return ide_id in _IDE_SCHEMAS


def resolve_mcp_command(root: Path, *, include_path: bool = True) -> tuple[str, list[str]]:
    """Return (command, args) for invoking `ai-wrap mcp` (optionally pinned to `--path <root>`)."""
    path_args = ["--path", str(root.resolve())] if include_path else []
    if getattr(sys, "frozen", False):
        return str(Path(sys.executable).resolve()), ["mcp", *path_args]
    parents = Path(aiorch.__file__).resolve().parents
    if len(parents) > 2 and (parents[2] / "pyproject.toml").exists():
        uv_bin = shutil.which("uv") or "uv"
        return uv_bin, ["--project", str(parents[2]), "run", "ai-wrap", "mcp", *path_args]
    if installed_bin := shutil.which("ai-wrap"):
        return installed_bin, ["mcp", *path_args]
    return shutil.which("uvx") or "uvx", ["ai-wrap", "mcp", *path_args]


def build_mcp_entry(root: Path, *, include_type: bool = True, include_path: bool = True) -> dict:
    command, args = resolve_mcp_command(root, include_path=include_path)
    entry: dict = {"command": command, "args": args}
    if include_type:
        entry["type"] = "stdio"
    return entry


_ASCII_FOLD = re.IGNORECASE | re.ASCII  # letters fold in ASCII only: a dotless "ı" is not an "i"
_CLI_NAME = re.compile(r"ai-wrap", _ASCII_FOLD)
_PYTHON_NAME = re.compile(r"python(?:w)?(?:\d+(?:\.\d+)*)?t?|py", _ASCII_FOLD)
_LAUNCHER_NAME = re.compile(r"uvx?", _ASCII_FOLD)
_EXE_SUFFIX = re.compile(r"\.exe\Z", _ASCII_FOLD)
_BLANKS = re.compile(r"[ \t]+")
_HOOK_MODULE = "aiorch.hooks"
_VALUE_LONG_OPTIONS = frozenset({"--check-hash-based-pycs"})
_UV_VALUE_OPTIONS = frozenset({"--project", "--directory", "--config-file", "--cache-dir", "--python", "-p"})

# The command shapes ai-wrap has written (v0.8.0 to now), after the program:
#   ai-wrap hook-event <event> [--format <format>]            (on PATH, or the frozen executable)
#   <python> -m aiorch.hooks <event> [--format <format>]      (fallback; interpreter options may precede -m)
# Also counted: `python -m aiorch.entrypoint hook-event <event> ...`, and `uv run` / `uvx` in front of ai-wrap.
# Anything else on the line (more words, operators, redirections, a second command, line breaks) is the user's own.
_HOOK_EVENTS = frozenset({"session-start", "stop", "pre-tool"})
_HOOK_FORMATS = frozenset({"claude", "cursor", "codex", "antigravity"})


def _program_and_words(command: str) -> tuple[str, list[str]] | None:
    """Split a hook command line into its program (unquoted) and the remaining words (spaces and tabs only)."""
    text = command.strip(" \t")
    if text.startswith("& "):  # PowerShell call operator
        text = text[2:].lstrip(" \t")
    if not text:
        return None
    if text[0] in "\"'":
        end = text.find(text[0], 1)
        rest = text[end + 1 :] if end > 1 else ""
        if end <= 1 or (rest and rest[0] not in " \t"):
            return None
        return text[1:end], [w for w in _BLANKS.split(rest) if w]
    words = _BLANKS.split(text)
    return words[0], words[1:]


def _base_name(program: str) -> str:
    return _EXE_SUFFIX.sub("", re.split(r"[\\/]", program)[-1])


def _module_words(words: list[str]) -> list[str] | None:
    """Words from the module name on, when interpreter options end in `-m`; None otherwise."""
    i = 0
    while i < len(words):
        word = words[i]
        if word in _VALUE_LONG_OPTIONS:
            i += 2
            continue
        if word.startswith("--") or word.startswith("-V:"):  # `py -V:<tag>` selects an interpreter
            i += 1
            continue
        if not word.startswith("-") or word == "-":
            return None
        for pos in range(1, len(word)):
            letter = word[pos]
            if letter == "m":
                attached = word[pos + 1 :]
                return [attached, *words[i + 1 :]] if attached else words[i + 1 :]
            if letter == "c":
                return None
            if letter in "XW":  # option with a value: attached, or the next word
                if pos == len(word) - 1:
                    i += 1
                break
        i += 1
    return None


def _is_hook_tail(words: list[str], *, event_required: bool) -> bool:
    """True for `<event> [--format <format>]`, the whole rest of a command ai-wrap writes."""
    if not words:
        return not event_required
    if words[0] not in _HOOK_EVENTS:
        return False
    rest = words[1:]
    return not rest or (len(rest) == 2 and rest[0] == "--format" and rest[1] in _HOOK_FORMATS)


def _skip_options(words: list[str], start: int) -> int:
    i = start
    while i < len(words) and words[i].startswith("-"):
        i += 2 if words[i] in _UV_VALUE_OPTIONS else 1
    return i


def _launcher_runs_hook(name: str, words: list[str]) -> bool:
    """`uv [options] run [options] ai-wrap hook-event ...` and `uvx [options] ai-wrap hook-event ...`."""
    i = _skip_options(words, 0)
    if name.lower() == "uv":
        if words[i : i + 1] != ["run"]:
            return False
        i = _skip_options(words, i + 1)
    if i >= len(words) or _CLI_NAME.fullmatch(_base_name(words[i])) is None:
        return False
    return words[i + 1 : i + 2] == ["hook-event"] and _is_hook_tail(words[i + 2 :], event_required=True)


def is_ai_wrap_handler(command: object) -> bool:
    """True when a hook command line is one ai-wrap writes: its own hook entry point and nothing else.

    Decided from the command's first word and its exact tail, so another tool's `hook-event` command, a user's wrapper
    script, or a line where the user added a redirect or a second command is never mistaken for ai-wrap's: a missed
    handler only adds a duplicate, a wrong match would change or remove someone else's entry.
    """
    if not isinstance(command, str) or "\r" in command or "\n" in command:
        return False
    split = _program_and_words(command)
    if split is None:
        return False
    program, words = split
    name = _base_name(program)
    if _CLI_NAME.fullmatch(name):
        return words[:1] == ["hook-event"] and _is_hook_tail(words[1:], event_required=True)
    if _PYTHON_NAME.fullmatch(name):
        tail = _module_words(words)
        if not tail:
            return False
        if tail[0] == _HOOK_MODULE:
            return _is_hook_tail(tail[1:], event_required=False)
        return tail[:2] == ["aiorch.entrypoint", "hook-event"] and _is_hook_tail(tail[2:], event_required=True)
    return _LAUNCHER_NAME.fullmatch(name) is not None and _launcher_runs_hook(name, words)


_BOM = b"\xef\xbb\xbf"
_STAMP_FORMAT = "%Y%m%dT%H%M%S%f"
_KEEP_TIMESTAMPED_BACKUPS = 3
_MAX_INDENT = 8


_MCP_HAND_EDIT = "add the ai-wrap entry by hand (`ai-wrap mcp config` prints it)"
_HOOKS_HAND_EDIT = "add ai-wrap's hook entries by hand"


def _load_json_config(path: Path, *, hand_edit: str = _MCP_HAND_EDIT) -> tuple[dict, bytes | None]:
    """Read an IDE JSON object. A missing file gives ({}, None); an empty file counts as an empty object."""
    if not path.exists():
        return {}, None
    raw = path.read_bytes()
    body = raw[len(_BOM) :] if raw.startswith(_BOM) else raw
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(
            f"Left {path} unchanged: it is not UTF-8 text. Save it as UTF-8 and run the command again."
        ) from exc
    if not text.strip():
        return {}, raw
    try:
        loaded = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"Left {path} unchanged: it is not plain JSON ({exc.msg}, line {exc.lineno}). "
            f"Remove comments or trailing commas, or {hand_edit}."
        ) from exc
    if not isinstance(loaded, dict):
        raise ValueError(f"Left {path} unchanged: expected a JSON object at the top level.")
    return loaded, raw


def _detect_indent(text: str) -> int | str:
    match = re.search(r'^([ \t]+)"', text, re.MULTILINE)
    if match is None:
        return 2
    lead = match.group(1)
    return "\t" if "\t" in lead else min(len(lead), _MAX_INDENT)


_LONE_SURROGATE = re.compile("[\ud800-\udfff]")


def _render_like(original: bytes | None, data: dict) -> str:
    """Serialize `data` with the indent and line endings of the file it replaces (the BOM is not written).

    Text is written as it is; a lone surrogate (valid as a JSON escape, not encodable as UTF-8) stays an escape.
    """
    previous = original.decode("utf-8", errors="replace") if original else ""
    text = json.dumps(data, indent=_detect_indent(previous), ensure_ascii=False)
    text = _LONE_SURROGATE.sub(lambda match: f"\\u{ord(match.group()):04x}", text) + "\n"
    return text.replace("\n", "\r\n") if b"\r\n" in (original or b"") else text


def _backup_sibling(path: Path, suffix: str) -> Path:
    return path.with_name(f"{path.name}.ai-wrap{suffix}")


def _timestamped_backups(path: Path) -> list[tuple[tuple[str, int], Path]]:
    """Timestamped backups of `path` as ((stamp, number), file), oldest first; a plain stamp is number 1."""
    pattern = re.compile(rf"^{re.escape(path.name)}\.ai-wrap\.(\d{{8}}T\d{{12}}Z)(?:-(\d+))?\.bak$")
    found: list[tuple[tuple[str, int], Path]] = []
    for sibling in path.parent.iterdir():
        match = pattern.match(sibling.name)
        if match:
            found.append(((match.group(1), int(match.group(2) or 1)), sibling))
    return sorted(found, key=lambda item: item[0])


def _prune_timestamped_backups(path: Path, keep: Path) -> None:
    """Delete all but the newest timestamped backups; `keep` (the one just written) is never deleted."""
    found = _timestamped_backups(path)
    for _key, stale in found[:-_KEEP_TIMESTAMPED_BACKUPS]:
        if stale == keep:
            continue
        try:
            stale.unlink()
        except OSError:
            pass


def _write_bytes(path: Path, raw: bytes) -> None:
    """Write `raw` exactly (no decoding), through a temp file in the same folder."""
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
        for attempt in range(5):
            try:
                os.replace(tmp_name, path)
                return
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.02 * (2**attempt))
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def backup_once(path: Path, raw: bytes) -> Path:
    """Keep an exact copy of `raw` (bytes, never decoded) before `path` changes.

    The first copy is `<name>.ai-wrap.bak` and is never replaced. Later copies are `<name>.ai-wrap.<UTC time>.bak`
    (`-<n>` is added when that time is taken, one above the highest number in use), and only the newest three of those
    are kept; the copy written by this call is always kept.
    """
    first = _backup_sibling(path, ".bak")
    if not first.exists():
        _write_bytes(first, raw)
        return first
    stamp = datetime.now(UTC).strftime(_STAMP_FORMAT) + "Z"
    taken = [number for (found_stamp, number), _file in _timestamped_backups(path) if found_stamp == stamp]
    number = max(taken) + 1 if taken else 1
    target = _backup_sibling(path, f".{stamp}.bak" if number == 1 else f".{stamp}-{number}.bak")
    _write_bytes(target, raw)
    _prune_timestamped_backups(path, target)
    return target


def _write_config(
    path: Path, original: bytes | None, before: dict, data: dict, *, dry_run: bool
) -> tuple[bool, str | None]:
    """Write `data` when it differs from `before`; returns (changed, backup path)."""
    changed = data != before
    if not changed or dry_run:
        return changed, None
    text = _render_like(original, data)  # rendered before anything is written
    backup = backup_once(path, original) if original is not None else None
    atomic_write_text(path, text)
    return True, str(backup) if backup is not None else None


def _expect_object(value: object, label: str, path: Path) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"Left {path} unchanged: expected '{label}' to be a JSON object.")
    return value


def _expect_list(value: object, label: str, path: Path) -> list:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"Left {path} unchanged: expected '{label}' to be a JSON list.")
    return value


def wire_ide_mcp(
    ide_id: str,
    root: Path,
    *,
    config_path: Path,
    dry_run: bool = False,
) -> dict:
    """Merge the `ai-wrap` MCP server entry into an IDE JSON config.

    An unchanged file is not rewritten; the first change keeps an exact copy as `<name>.ai-wrap.bak`, later changes add
    timestamped backups (newest three kept).
    """
    if ide_id not in _IDE_SCHEMAS:
        raise ValueError(f"Unsupported IDE '{ide_id}'. Choose from {', '.join(_IDE_SCHEMAS)}")
    top_key, include_type, include_path = _IDE_SCHEMAS[ide_id]
    entry = build_mcp_entry(root, include_type=include_type, include_path=include_path)

    data, original = _load_json_config(config_path)
    before = copy.deepcopy(data)
    section = _expect_object(data.get(top_key), top_key, config_path)
    section["ai-wrap"] = entry
    data[top_key] = section
    changed, backup_path = _write_config(config_path, original, before, data, dry_run=dry_run)
    return {
        "ide": ide_id,
        "path": str(config_path),
        "backup": backup_path,
        "changed": changed,
        "dry_run": dry_run,
    }


def mcp_entry_present(ide_id: str, config_path: Path) -> bool:
    """True when the IDE's MCP config already holds an `ai-wrap` server entry."""
    if ide_id not in _IDE_SCHEMAS or not config_path.is_file():
        return False
    data, _raw = _load_json_config(config_path)
    section = data.get(_IDE_SCHEMAS[ide_id][0])
    return isinstance(section, dict) and "ai-wrap" in section


def resolve_hook_command(event: str, *, fmt: str | None = None) -> str:
    """Resolve a shell-agnostic CLI command string for lifecycle hooks (never uvx)."""
    suffix = f" --format {fmt}" if fmt else ""
    if shutil.which("ai-wrap"):
        return f"ai-wrap hook-event {event}{suffix}"
    exe = sys.executable
    quoted = f'"{exe}"' if " " in exe else exe
    if getattr(sys, "frozen", False):
        return f"{quoted} hook-event {event}{suffix}"
    return f"{quoted} -m aiorch.hooks {event}{suffix}"


def _build_antigravity_hooks_json(*, shell_guard: bool = False) -> str:
    hooks: dict[str, list[dict]] = {
        "SessionStart": [
            {
                "type": "command",
                "command": resolve_hook_command("session-start", fmt="antigravity"),
                "timeout": 10,
            }
        ],
        "Stop": [
            {
                "type": "command",
                "command": resolve_hook_command("stop"),
                "timeout": 10,
            }
        ],
    }
    if shell_guard:
        hooks["PreToolUse"] = [
            {
                "matcher": "run_command",
                "hooks": [
                    {
                        "type": "command",
                        "command": resolve_hook_command("pre-tool", fmt="antigravity"),
                        "timeout": 5,
                    }
                ],
            }
        ]
    return json.dumps({"ai-wrap-handoff": hooks}, indent=2) + "\n"


_CLAUDE_BASE_KEYS = ("SessionStart", "Stop")


def _file_text_or_none(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def wire_antigravity_plugin(
    plugins_root: Path,
    *,
    include_mcp: bool = False,
    shell_guard: bool = False,
    dry_run: bool = False,
) -> dict:
    """Install packaged Antigravity plugin (hooks, rules, skills) into plugins_root/ai-wrap."""
    target_dir = plugins_root / "ai-wrap"
    pkg = importlib.resources.files("aiorch.plugins.antigravity")
    files_map: dict[str, str] = {
        "plugin.json": (pkg / "plugin.json").read_text(encoding="utf-8"),
        "hooks.json": _build_antigravity_hooks_json(shell_guard=shell_guard),
        "rules/AGENTS.md": (pkg / "rules" / "AGENTS.md").read_text(encoding="utf-8"),
        "skills/ai-wrap-workflow/SKILL.md": (pkg / "skills" / "ai-wrap-workflow" / "SKILL.md").read_text(
            encoding="utf-8"
        ),
    }
    if include_mcp:
        files_map["mcp_config.json"] = (pkg / "mcp_config.json").read_text(encoding="utf-8")

    changed_files = [rel for rel, content in files_map.items() if _file_text_or_none(target_dir / rel) != content]
    hooks_file = target_dir / "hooks.json"
    backup_path: str | None = None
    if not dry_run and changed_files:
        if "hooks.json" in changed_files and hooks_file.is_file():
            backup_path = str(backup_once(hooks_file, hooks_file.read_bytes()))
        for rel in changed_files:
            atomic_write_text(target_dir / rel, files_map[rel])
    return {
        "ide": "antigravity_hooks",
        "path": str(target_dir),
        "files": sorted(files_map),
        "backup": backup_path,
        "changed": bool(changed_files),
        "dry_run": dry_run,
    }


def _replace_in_place(entries: list, canonical: dict | None, placed: bool) -> tuple[list, bool, bool]:
    """ai-wrap's entries: the first becomes `canonical` (if given and not yet placed); the rest are dropped."""
    kept, had_ours = [], False
    for entry in entries:
        if isinstance(entry, dict) and is_ai_wrap_handler(entry.get("command")):
            had_ours = True
            if canonical is not None and not placed:
                kept.append({**entry, **canonical})  # keeps extra keys the user added to the handler
                placed = True
            continue
        kept.append(entry)
    return kept, had_ours, placed


def _update_claude_hook_event(
    hooks_section: dict,
    key: str,
    event: str,
    *,
    fmt: str = "claude",
    remove: bool,
    settings_path: Path,
    matcher: str | None = None,
    timeout: int = 10,
) -> None:
    existing = hooks_section.get(key)
    groups_in = _expect_list(existing, f"hooks.{key}", settings_path)
    canonical = (
        None if remove else {"type": "command", "command": resolve_hook_command(event, fmt=fmt), "timeout": timeout}
    )
    groups: list = []
    placed = False
    for group in groups_in:
        handlers = group.get("hooks") if isinstance(group, dict) else None
        if not isinstance(handlers, list):
            groups.append(group)
            continue
        kept, had_ours, placed = _replace_in_place(handlers, canonical, placed)
        if not had_ours:
            groups.append(group)
        elif kept:
            groups.append({**group, "hooks": kept})
    if canonical is not None and not placed:
        new_group: dict[str, object] = {"hooks": [canonical]}
        groups.append({"matcher": matcher, **new_group} if matcher is not None else new_group)
    if groups:
        hooks_section[key] = groups
    elif existing:
        hooks_section.pop(key, None)


def _claude_handlers_present(hooks_section: dict, keys: tuple[str, ...]) -> bool:
    for key in keys:
        groups = hooks_section.get(key)
        for group in groups if isinstance(groups, list) else []:
            handlers = group.get("hooks") if isinstance(group, dict) else None
            for handler in handlers if isinstance(handlers, list) else []:
                if isinstance(handler, dict) and is_ai_wrap_handler(handler.get("command")):
                    return True
    return False


def _update_pre_tool(hooks_section: dict, *, fmt: str, remove: bool, settings_path: Path) -> None:
    _update_claude_hook_event(
        hooks_section,
        "PreToolUse",
        "pre-tool",
        fmt=fmt,
        remove=remove,
        settings_path=settings_path,
        matcher="Bash",
        timeout=5,
    )


def _wire_claude_style_hooks(
    settings_path: Path,
    *,
    ide_label: str,
    fmt: str,
    manage_pre_tool: bool = False,
    shell_guard: bool = False,
    dry_run: bool = False,
    remove: bool = False,
    pre_tool_only: bool = False,
) -> dict:
    data, original = _load_json_config(settings_path, hand_edit=_HOOKS_HAND_EDIT)
    before = copy.deepcopy(data)
    hooks_section = _expect_object(data.get("hooks"), "hooks", settings_path)
    had_hooks = bool(hooks_section)
    installed = _claude_handlers_present(hooks_section, _CLAUDE_BASE_KEYS)

    if not pre_tool_only:
        for key, event in (("SessionStart", "session-start"), ("Stop", "stop")):
            _update_claude_hook_event(hooks_section, key, event, fmt=fmt, remove=remove, settings_path=settings_path)
    if manage_pre_tool and not (pre_tool_only and shell_guard and not installed and not remove):
        _update_pre_tool(hooks_section, fmt=fmt, remove=(remove or not shell_guard), settings_path=settings_path)

    if hooks_section:
        data["hooks"] = hooks_section
    elif had_hooks:
        data.pop("hooks", None)
    changed, backup_path = _write_config(settings_path, original, before, data, dry_run=dry_run)
    return {
        "ide": ide_label,
        "path": str(settings_path),
        "removed": remove,
        "backup": backup_path,
        "changed": changed,
        "hooks_installed": _claude_handlers_present(hooks_section, _CLAUDE_BASE_KEYS),
        "dry_run": dry_run,
    }


def wire_claude_hooks(
    settings_path: Path,
    *,
    shell_guard: bool = False,
    dry_run: bool = False,
    remove: bool = False,
    pre_tool_only: bool = False,
) -> dict:
    """Idempotently install or remove ai-wrap SessionStart/Stop/PreToolUse hooks in Claude Code settings.json.

    Only ai-wrap's own handlers change, in place; other handlers and keys stay. With `pre_tool_only` the SessionStart
    and Stop handlers are left as they are, and the PreToolUse handler is added only where ai-wrap hooks are installed.
    """
    return _wire_claude_style_hooks(
        settings_path,
        ide_label="claude_code_hooks",
        fmt="claude",
        manage_pre_tool=True,
        shell_guard=shell_guard,
        dry_run=dry_run,
        remove=remove,
        pre_tool_only=pre_tool_only,
    )


def wire_codex_hooks(
    hooks_path: Path,
    *,
    dry_run: bool = False,
    remove: bool = False,
) -> dict:
    """Idempotently install or remove ai-wrap SessionStart/Stop hooks in Codex CLI hooks.json."""
    return _wire_claude_style_hooks(hooks_path, ide_label="codex_hooks", fmt="codex", dry_run=dry_run, remove=remove)


def _update_cursor_hook_event(hooks_section: dict, key: str, event: str, *, remove: bool, hooks_path: Path) -> None:
    existing = hooks_section.get(key)
    entries_in = _expect_list(existing, f"hooks.{key}", hooks_path)
    canonical = None if remove else {"command": resolve_hook_command(event, fmt="cursor")}
    entries, _had_ours, placed = _replace_in_place(entries_in, canonical, False)
    if canonical is not None and not placed:
        entries.append(canonical)
    if entries:
        hooks_section[key] = entries
    elif existing:
        hooks_section.pop(key, None)


def wire_cursor_hooks(
    hooks_path: Path,
    *,
    dry_run: bool = False,
    remove: bool = False,
) -> dict:
    """Idempotently install or remove ai-wrap sessionStart/stop hooks in Cursor hooks.json."""
    data, original = _load_json_config(hooks_path, hand_edit=_HOOKS_HAND_EDIT)
    before = copy.deepcopy(data)
    hooks_section = _expect_object(data.get("hooks"), "hooks", hooks_path)
    had_hooks = bool(hooks_section)

    for key, event in (("sessionStart", "session-start"), ("stop", "stop")):
        _update_cursor_hook_event(hooks_section, key, event, remove=remove, hooks_path=hooks_path)

    if hooks_section:
        if "version" not in data:
            data["version"] = 1
        data["hooks"] = hooks_section
    elif had_hooks:
        data.pop("hooks", None)
    changed, backup_path = _write_config(hooks_path, original, before, data, dry_run=dry_run)
    return {
        "ide": "cursor_hooks",
        "path": str(hooks_path),
        "removed": remove,
        "backup": backup_path,
        "changed": changed,
        "dry_run": dry_run,
    }


def hooks_present(path: Path, kind: str) -> bool:
    """True when a hooks file holds an ai-wrap handler; `kind` is "cursor" or a Claude-style file ("claude")."""
    if not path.is_file():
        return False
    data, _raw = _load_json_config(path, hand_edit=_HOOKS_HAND_EDIT)
    hooks_section = data.get("hooks")
    if not isinstance(hooks_section, dict):
        return False
    if kind == "cursor":
        return any(
            isinstance(entry, dict) and is_ai_wrap_handler(entry.get("command"))
            for entries in hooks_section.values()
            if isinstance(entries, list)
            for entry in entries
        )
    return _claude_handlers_present(hooks_section, tuple(hooks_section))


def remove_ide_hooks(
    *,
    antigravity_plugins_dir: Path | None = None,
    claude_settings_path: Path | None = None,
    cursor_hooks_path: Path | None = None,
    codex_hooks_path: Path | None = None,
    dry_run: bool = False,
) -> list[dict]:
    """Remove installed ai-wrap hooks across Antigravity, Claude Code, Cursor, and Codex CLI.

    A config that cannot be read is reported with an `error` entry and left as it is; the others are still processed.
    """
    results: list[dict] = []
    if antigravity_plugins_dir is not None:
        plugin_dir = antigravity_plugins_dir / "ai-wrap"
        if plugin_dir.is_dir():
            if not dry_run:
                shutil.rmtree(plugin_dir, ignore_errors=True)
            results.append({"ide": "antigravity_hooks", "path": str(plugin_dir), "removed": True, "dry_run": dry_run})
    for label, path, remover in (
        ("claude_code_hooks", claude_settings_path, wire_claude_hooks),
        ("cursor_hooks", cursor_hooks_path, wire_cursor_hooks),
        ("codex_hooks", codex_hooks_path, wire_codex_hooks),
    ):
        if path is None or not path.is_file():
            continue
        try:
            results.append(remover(path, dry_run=dry_run, remove=True))
        except (ValueError, OSError) as exc:
            results.append(
                {
                    "ide": label,
                    "path": str(path),
                    "removed": False,
                    "changed": False,
                    "error": str(exc),
                    "dry_run": dry_run,
                }
            )
    return results
