"""Shared MCP server command resolver + safe per-IDE config merging (D5-safe)."""

from __future__ import annotations

import json
import shutil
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


def resolve_mcp_command(root: Path, *, include_path: bool = True) -> tuple[str, list[str]]:
    """Return (command, args) for invoking `ai-wrap mcp` (optionally pinned to `--path <root>`)."""
    path_args = ["--path", str(root.resolve())] if include_path else []
    candidate_root = Path(aiorch.__file__).resolve().parents[2]
    if (candidate_root / "pyproject.toml").exists():
        uv_bin = shutil.which("uv") or "uv"
        return uv_bin, ["--project", str(candidate_root), "run", "ai-wrap", "mcp", *path_args]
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
