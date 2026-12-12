"""Shared MCP server command resolver + safe per-IDE config merging (D5-safe)."""

from __future__ import annotations

import importlib.resources
import json
import shutil
import sys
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


def wire_ide_mcp(
    ide_id: str,
    root: Path,
    *,
    config_path: Path,
    dry_run: bool = False,
) -> dict:
    """Merge the `ai-wrap` MCP server entry into an IDE JSON file safely with .bak backup."""
    if ide_id not in _IDE_SCHEMAS:
        raise ValueError(f"Unsupported IDE '{ide_id}'. Choose from {', '.join(_IDE_SCHEMAS)}")
    top_key, include_type, include_path = _IDE_SCHEMAS[ide_id]
    entry = build_mcp_entry(root, include_type=include_type, include_path=include_path)

    existing_data: dict = {}
    had_file = config_path.exists()
    raw_existing = ""
    if had_file:
        try:
            raw_existing = config_path.read_text(encoding="utf-8-sig")
            loaded = json.loads(raw_existing)
        except (OSError, ValueError) as exc:
            raise ValueError(f"Refusing to modify invalid JSON in {config_path}: {exc}") from exc
        if not isinstance(loaded, dict):
            raise ValueError(f"Expected top-level JSON object in {config_path}")
        existing_data = loaded

    section = existing_data.get(top_key)
    if section is None:
        section = {}
    elif not isinstance(section, dict):
        raise ValueError(f"Expected '{top_key}' to be a JSON object in {config_path}")

    section["ai-wrap"] = entry
    existing_data[top_key] = section
    rendered = json.dumps(existing_data, indent=2) + "\n"

    backup_path: str | None = None
    if not dry_run:
        if had_file:
            bak = config_path.with_name(config_path.name + ".ai-wrap.bak")
            atomic_write_text(bak, raw_existing)
            backup_path = str(bak)
        atomic_write_text(config_path, rendered)

    return {
        "ide": ide_id,
        "path": str(config_path),
        "backup": backup_path,
        "dry_run": dry_run,
    }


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

    hooks_file = target_dir / "hooks.json"
    backup_path: str | None = None
    if not dry_run:
        if hooks_file.is_file():
            bak = hooks_file.with_name("hooks.json.ai-wrap.bak")
            atomic_write_text(bak, hooks_file.read_text(encoding="utf-8-sig"))
            backup_path = str(bak)
        for rel, content in files_map.items():
            atomic_write_text(target_dir / rel, content)
    return {
        "ide": "antigravity_hooks",
        "path": str(target_dir),
        "files": sorted(files_map),
        "backup": backup_path,
        "dry_run": dry_run,
    }


def _is_ai_wrap_hook_group(group: object) -> bool:
    if not isinstance(group, dict):
        return False
    handlers = group.get("hooks")
    if not isinstance(handlers, list):
        return False
    for handler in handlers:
        cmd = str(handler.get("command", "")) if isinstance(handler, dict) else ""
        if "hook-event " in cmd or "aiorch.hooks" in cmd:
            return True
    return False


def _load_json_dict(path: Path) -> tuple[dict, str, bool]:
    if not path.exists():
        return {}, "", False
    try:
        raw = path.read_text(encoding="utf-8-sig")
        loaded = json.loads(raw)
    except (OSError, ValueError) as exc:
        raise ValueError(f"Refusing to modify invalid JSON in {path}: {exc}") from exc
    if not isinstance(loaded, dict):
        raise ValueError(f"Expected top-level JSON object in {path}")
    return loaded, raw, True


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
    existing_list = hooks_section.get(key)
    if existing_list is None:
        groups: list = []
    elif isinstance(existing_list, list):
        groups = [g for g in existing_list if not _is_ai_wrap_hook_group(g)]
    else:
        raise ValueError(f"Expected 'hooks.{key}' to be a JSON list in {settings_path}")
    if not remove:
        group: dict[str, object] = {
            "hooks": [{"type": "command", "command": resolve_hook_command(event, fmt=fmt), "timeout": timeout}]
        }
        if matcher is not None:
            group = {"matcher": matcher, **group}
        groups.append(group)
    if groups:
        hooks_section[key] = groups
    else:
        hooks_section.pop(key, None)


def _wire_claude_style_hooks(
    settings_path: Path,
    *,
    ide_label: str,
    fmt: str,
    manage_pre_tool: bool = False,
    shell_guard: bool = False,
    dry_run: bool = False,
    remove: bool = False,
) -> dict:
    data, raw_existing, had_file = _load_json_dict(settings_path)
    hooks_section = data.get("hooks")
    if hooks_section is None:
        hooks_section = {}
    elif not isinstance(hooks_section, dict):
        raise ValueError(f"Expected 'hooks' to be a JSON object in {settings_path}")

    for key, event in (("SessionStart", "session-start"), ("Stop", "stop")):
        _update_claude_hook_event(hooks_section, key, event, fmt=fmt, remove=remove, settings_path=settings_path)
    if manage_pre_tool:
        _update_claude_hook_event(
            hooks_section,
            "PreToolUse",
            "pre-tool",
            fmt=fmt,
            remove=(remove or not shell_guard),
            settings_path=settings_path,
            matcher="Bash",
            timeout=5,
        )

    if hooks_section:
        data["hooks"] = hooks_section
    else:
        data.pop("hooks", None)

    backup_path: str | None = None
    if not dry_run and (had_file or not remove):
        if had_file:
            bak = settings_path.with_name(settings_path.name + ".ai-wrap.bak")
            atomic_write_text(bak, raw_existing)
            backup_path = str(bak)
        atomic_write_text(settings_path, json.dumps(data, indent=2) + "\n")
    return {
        "ide": ide_label,
        "path": str(settings_path),
        "removed": remove,
        "backup": backup_path,
        "dry_run": dry_run,
    }


def wire_claude_hooks(
    settings_path: Path,
    *,
    shell_guard: bool = False,
    dry_run: bool = False,
    remove: bool = False,
) -> dict:
    """Idempotently install or remove ai-wrap SessionStart/Stop/PreToolUse hooks in Claude Code settings.json."""
    return _wire_claude_style_hooks(
        settings_path,
        ide_label="claude_code_hooks",
        fmt="claude",
        manage_pre_tool=True,
        shell_guard=shell_guard,
        dry_run=dry_run,
        remove=remove,
    )


def wire_codex_hooks(
    hooks_path: Path,
    *,
    dry_run: bool = False,
    remove: bool = False,
) -> dict:
    """Idempotently install or remove ai-wrap SessionStart/Stop hooks in Codex CLI hooks.json."""
    return _wire_claude_style_hooks(hooks_path, ide_label="codex_hooks", fmt="codex", dry_run=dry_run, remove=remove)


def _is_ai_wrap_cursor_hook(entry: object) -> bool:
    if not isinstance(entry, dict):
        return False
    cmd = str(entry.get("command", ""))
    return "hook-event " in cmd or "aiorch.hooks" in cmd


def _update_cursor_hook_event(hooks_section: dict, key: str, event: str, *, remove: bool, hooks_path: Path) -> None:
    existing_list = hooks_section.get(key)
    if existing_list is None:
        entries: list = []
    elif isinstance(existing_list, list):
        entries = [e for e in existing_list if not _is_ai_wrap_cursor_hook(e)]
    else:
        raise ValueError(f"Expected 'hooks.{key}' to be a JSON list in {hooks_path}")
    if not remove:
        entries.append({"command": resolve_hook_command(event, fmt="cursor")})
    if entries:
        hooks_section[key] = entries
    else:
        hooks_section.pop(key, None)


def wire_cursor_hooks(
    hooks_path: Path,
    *,
    dry_run: bool = False,
    remove: bool = False,
) -> dict:
    """Idempotently install or remove ai-wrap sessionStart/stop hooks in Cursor hooks.json."""
    data, raw_existing, had_file = _load_json_dict(hooks_path)
    hooks_section = data.get("hooks")
    if hooks_section is None:
        hooks_section = {}
    elif not isinstance(hooks_section, dict):
        raise ValueError(f"Expected 'hooks' to be a JSON object in {hooks_path}")

    for key, event in (("sessionStart", "session-start"), ("stop", "stop")):
        _update_cursor_hook_event(hooks_section, key, event, remove=remove, hooks_path=hooks_path)

    if hooks_section:
        if "version" not in data:
            data["version"] = 1
        data["hooks"] = hooks_section
    else:
        data.pop("hooks", None)

    backup_path: str | None = None
    if not dry_run and (had_file or not remove):
        if had_file:
            bak = hooks_path.with_name(hooks_path.name + ".ai-wrap.bak")
            atomic_write_text(bak, raw_existing)
            backup_path = str(bak)
        atomic_write_text(hooks_path, json.dumps(data, indent=2) + "\n")
    return {
        "ide": "cursor_hooks",
        "path": str(hooks_path),
        "removed": remove,
        "backup": backup_path,
        "dry_run": dry_run,
    }


def remove_ide_hooks(
    *,
    antigravity_plugins_dir: Path | None = None,
    claude_settings_path: Path | None = None,
    cursor_hooks_path: Path | None = None,
    codex_hooks_path: Path | None = None,
    dry_run: bool = False,
) -> list[dict]:
    """Remove installed ai-wrap hooks across Antigravity, Claude Code, Cursor, and Codex CLI."""
    results: list[dict] = []
    if antigravity_plugins_dir is not None:
        plugin_dir = antigravity_plugins_dir / "ai-wrap"
        if plugin_dir.is_dir():
            if not dry_run:
                shutil.rmtree(plugin_dir, ignore_errors=True)
            results.append({"ide": "antigravity_hooks", "path": str(plugin_dir), "removed": True, "dry_run": dry_run})
    for path, remover in (
        (claude_settings_path, wire_claude_hooks),
        (cursor_hooks_path, wire_cursor_hooks),
        (codex_hooks_path, wire_codex_hooks),
    ):
        if path is not None and path.is_file():
            results.append(remover(path, dry_run=dry_run, remove=True))
    return results
