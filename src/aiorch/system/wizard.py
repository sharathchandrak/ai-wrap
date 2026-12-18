"""`ai-wrap doctor` diagnostics and guided `ai-wrap setup` onboarding wizard (D5-safe)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unicodedata
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import typer
from rich.console import Console
from rich.markup import escape as rich_escape
from rich.panel import Panel
from rich.table import Table

from aiorch import __version__
from aiorch.compress.ollama_client import OllamaClient, OllamaError, canonical_ollama_tag
from aiorch.config import (
    ConfigError,
    GlobalConfig,
    load_global_config,
    resolve_embed_runtime,
    resolve_runtime_url,
    save_profile_selection,
    set_shell_guard,
)
from aiorch.state import gitinfo
from aiorch.state.ide_sync import sync_ide_shims
from aiorch.state.store import context_dir, init_context, install_post_commit_hook, validate_context
from aiorch.state.tier0 import available_checks
from aiorch.system.ide_wire import (
    hooks_present,
    mcp_entry_present,
    remove_ide_hooks,
    supports_mcp_wiring,
    wire_antigravity_plugin,
    wire_claude_hooks,
    wire_codex_hooks,
    wire_cursor_hooks,
    wire_ide_mcp,
)
from aiorch.system.probe import MachineReport, probe_machine
from aiorch.system.recommender import ModelChoice, recommend_models


def _check_hardware_item(report: MachineReport, cfg: GlobalConfig) -> dict:
    if report.gpus:
        gpu_desc = ", ".join(f"{g.name} ({g.usable_vram_gb:.1f} GB usable)" for g in report.gpus)
    else:
        gpu_desc = "No dedicated GPU detected (CPU mode)"
    detail = f"{report.os_name} {report.arch} | RAM {report.total_ram_gb:.1f} GB | {gpu_desc}"
    fix = ""
    if cfg.default_profile != report.recommended_profile:
        detail += f" (configured='{cfg.default_profile}', recommended='{report.recommended_profile}')"
        fix = f"Run `ai-wrap setup` to switch profile to '{report.recommended_profile}'."
    return {"name": "Hardware & Profile", "status": "PASS", "detail": detail, "fix": fix}


def _check_ollama_item(report: MachineReport, cfg: GlobalConfig) -> dict:
    ol = report.ollama
    if not ol.reachable and ol.error == "skipped":
        return {
            "name": "Ollama (local LLM)",
            "status": "PASS" if ol.binary_found else "WARN",
            "detail": (
                f"Binary installed; live check skipped (--no-ollama) for {ol.base_url}"
                if ol.binary_found
                else "Not installed; live check skipped (--no-ollama)"
            ),
            "fix": "" if ol.binary_found else f"Install: {report.install_commands['ollama']}",
        }
    if not ol.binary_found and not ol.reachable:
        return {
            "name": "Ollama (local LLM)",
            "status": "WARN",
            "detail": "Not installed/reachable (optional: subscription IDE & MCP work without it).",
            "fix": f"Install: {report.install_commands['ollama']}",
        }
    if not ol.reachable:
        return {
            "name": "Ollama (local LLM)",
            "status": "WARN",
            "detail": f"Installed but unreachable at {ol.base_url}",
            "fix": "Start Ollama (`ollama serve` or launch the desktop app).",
        }
    profile = cfg.profile()
    needed = [profile.router, profile.coder]
    installed = {canonical_ollama_tag(name) for name in ol.models}
    missing = [m for m in needed if canonical_ollama_tag(m) not in installed]
    if missing:
        return {
            "name": "Ollama (local LLM)",
            "status": "WARN",
            "detail": f"v{ol.version or '?'} at {ol.base_url} — missing: {', '.join(missing)}",
            "fix": " ".join(f"ollama pull {m}" for m in dict.fromkeys(missing)),
        }
    return {
        "name": "Ollama (local LLM)",
        "status": "PASS",
        "detail": f"v{ol.version or '?'} at {ol.base_url} ({len(ol.models)} model(s) ready)",
        "fix": "",
    }


def _check_repo_item(root: Path) -> dict:
    if not context_dir(root).is_dir():
        return {
            "name": "Repo .ai-context/",
            "status": "WARN",
            "detail": f"Not initialized in {root}",
            "fix": "Run `ai-wrap init` inside your repository.",
        }
    issues = validate_context(root)
    if issues:
        return {
            "name": "Repo .ai-context/",
            "status": "MISSING",
            "detail": "; ".join(issues[:2]),
            "fix": "Run `ai-wrap validate` for full details.",
        }
    checks = available_checks(root)
    return {
        "name": "Repo .ai-context/",
        "status": "PASS",
        "detail": f"Valid ({len(checks)} Tier 0 check(s) detected)",
        "fix": "",
    }


_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _check_none_runtime_item(report: MachineReport, cfg: GlobalConfig, lr: dict[str, Any]) -> dict:
    base_detail = "Deterministic-only mode enabled (local LLM backend disabled)"
    embed_spec = resolve_embed_runtime(cfg)
    if embed_spec is None:
        return {"name": "Local LLM Runtime", "status": "PASS", "detail": base_detail, "fix": ""}
    emb_backend, emb_url, _ = embed_spec
    if report.ollama.error == "skipped" and lr.get("embed_reachable") is None:
        return {
            "name": "Local LLM Runtime",
            "status": "PASS",
            "detail": f"{base_detail}; split embed ({emb_backend} at {emb_url}) skipped (--no-ollama)",
            "fix": "",
        }
    if lr.get("embed_reachable") is False:
        err = lr.get("embed_error") or "offline"
        return {
            "name": "Local LLM Runtime",
            "status": "WARN",
            "detail": f"{base_detail}; split embed unreachable at {emb_url}: {err}",
            "fix": f"Start embedding server at {emb_url} or run `ai-wrap models runtime --embed-backend disabled`.",
        }
    return {
        "name": "Local LLM Runtime",
        "status": "PASS",
        "detail": f"{base_detail}; split embed ready ({emb_backend} at {emb_url})",
        "fix": "",
    }


def _check_openai_compat_item(report: MachineReport, cfg: GlobalConfig, lr: dict[str, Any]) -> dict:
    base_url = str(lr.get("base_url") or resolve_runtime_url(cfg))
    if report.ollama.error == "skipped" and not lr.get("reachable") and lr.get("error") is None:
        return {
            "name": "Local LLM Runtime",
            "status": "PASS",
            "detail": f"OpenAI-compatible live check skipped (--no-ollama) for {base_url}",
            "fix": "",
        }
    if not lr.get("reachable"):
        err = lr.get("error") or "offline"
        return {
            "name": "Local LLM Runtime",
            "status": "WARN",
            "detail": f"OpenAI-compatible runtime unreachable at {base_url}: {err}",
            "fix": f"Start server at {base_url} or verify `[local_runtime]` in config.toml.",
        }
    if lr.get("embed_reachable") is False:
        err = lr.get("embed_error") or "offline"
        return {
            "name": "Local LLM Runtime",
            "status": "WARN",
            "detail": f"Chat reachable at {base_url}, but split embed unreachable ({err})",
            "fix": "Verify local_runtime.embed_base_url or run `ai-wrap models runtime --embed-backend disabled`.",
        }
    installed = list(lr.get("installed") or [])
    models_desc = ", ".join(installed[:4]) or "unknown"
    return {
        "name": "Local LLM Runtime",
        "status": "PASS",
        "detail": f"OpenAI-compatible runtime at {base_url} ({len(installed)} model(s): {models_desc})",
        "fix": "",
    }


def _check_local_runtime_item(report: MachineReport, cfg: GlobalConfig) -> dict:
    backend = cfg.local_runtime.backend
    lr: dict[str, Any] = dict(report.local_runtime or {})
    if backend == "none":
        return _check_none_runtime_item(report, cfg, lr)
    if backend == "openai_compat":
        return _check_openai_compat_item(report, cfg, lr)
    item = _check_ollama_item(report, cfg)
    if lr.get("embed_reachable") is False and lr.get("embed_error"):
        item["status"] = "WARN"
        item["detail"] += f"; split embed unreachable ({lr.get('embed_base_url', '')}): {lr['embed_error']}"
    return item


def _check_runtime_auth_warning(cfg: GlobalConfig) -> dict | None:
    if cfg.local_runtime.backend != "openai_compat" or not cfg.local_runtime.api_key_env:
        return None
    url = resolve_runtime_url(cfg)
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "http" and host not in _LOOPBACK_HOSTS:
        return {
            "name": "Runtime Auth Transport",
            "status": "WARN",
            "detail": f"Bearer token '{cfg.local_runtime.api_key_env}' configured over cleartext HTTP to {url}",
            "fix": "Use https:// or loopback/SSH tunneling instead of plain HTTP for remote endpoints.",
        }
    return None


def _check_antigravity_plugin_item(report: MachineReport) -> dict | None:
    agy = next((i for i in report.ides if i.id == "antigravity" and i.detected), None)
    if agy is None:
        return None
    plugin_json = Path(agy.config_path).parent / "plugins" / "ai-wrap" / "plugin.json"
    if not plugin_json.is_file():
        return {
            "name": "Antigravity Plugin",
            "status": "WARN",
            "detail": f"Not installed at {plugin_json.parent}",
            "fix": "Run `ai-wrap setup` to install the packaged Antigravity hooks, rules and skill.",
        }
    try:
        data = json.loads(plugin_json.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {
            "name": "Antigravity Plugin",
            "status": "WARN",
            "detail": f"Unreadable {plugin_json}: {exc}",
            "fix": (
                "Run `ai-wrap setup --refresh-ide` to refresh Antigravity plugin files "
                "(hooks, rules, skill, plugin.json)."
            ),
        }
    installed_ver = str(data.get("version") or "").strip() if isinstance(data, dict) else ""
    if installed_ver == __version__:
        return {
            "name": "Antigravity Plugin",
            "status": "PASS",
            "detail": f"v{installed_ver} in sync ({plugin_json.parent})",
            "fix": "",
        }
    return {
        "name": "Antigravity Plugin",
        "status": "WARN",
        "detail": f"Installed v{installed_ver or 'unknown'} differs from CLI v{__version__}",
        "fix": "Run `ai-wrap setup --refresh-ide` to refresh Antigravity plugin files.",
    }


def global_config_message(exc: ConfigError) -> str:
    """One line for an unusable global config: its first error line and how to start over."""
    lines = str(exc).splitlines()
    first = lines[0] if lines else "Invalid global config."
    return f"{first} Fix the file, or move it aside and run `ai-wrap init --global`."


def _doctor_config(cfg: GlobalConfig | None) -> tuple[GlobalConfig, dict | None]:
    """The config to diagnose with, plus a MISSING row when the global config cannot be used."""
    try:
        active = cfg if cfg is not None else load_global_config()
        active.profile()
    except ConfigError as exc:
        message = global_config_message(exc)
        row = {
            "name": "Global config",
            "status": "MISSING",
            "detail": message.split(" Fix the file,", 1)[0],
            "fix": message,
        }
        return GlobalConfig(), row
    return active, None


def build_doctor_checks(root: Path, report: MachineReport, cfg: GlobalConfig | None = None) -> tuple[list[dict], bool]:
    """Assemble structured PASS/WARN/MISSING readiness checks and overall health flag."""
    active_cfg, config_item = _doctor_config(cfg)
    git_item = (
        {"name": "Git", "status": "PASS", "detail": report.git_version or "installed", "fix": ""}
        if report.tools.get("git")
        else {"name": "Git", "status": "MISSING", "detail": "git not found on PATH", "fix": "Install Git."}
    )
    uv_item = (
        {"name": "uv / uvx", "status": "PASS", "detail": "available", "fix": ""}
        if report.tools.get("uv")
        else {"name": "uv / uvx", "status": "WARN", "detail": "not on PATH", "fix": report.install_commands["uv"]}
    )
    llmfit_item = (
        {"name": "llmfit", "status": "PASS", "detail": "available (hardware model fitter)", "fix": ""}
        if report.tools.get("llmfit")
        else {
            "name": "llmfit",
            "status": "WARN",
            "detail": "optional (using built-in hardware scorer)",
            "fix": report.install_commands["llmfit"],
        }
    )
    found_ides = [i.name for i in report.ides if i.detected]
    ide_item = {
        "name": "Detected IDEs",
        "status": "PASS" if found_ides else "WARN",
        "detail": ", ".join(found_ides) if found_ides else "none detected automatically",
        "fix": "" if found_ides else "Run `ai-wrap mcp config` for manual IDE snippets.",
    }
    proxy_item = {
        "name": "Optional [proxy]",
        "status": "PASS" if report.proxy_installed else "WARN",
        "detail": "fastapi + uvicorn installed" if report.proxy_installed else "not installed (core-only mode)",
        "fix": "" if report.proxy_installed else "pip install 'ai-wrap[proxy]'",
    }

    repo_item = _check_repo_item(root)
    checks = [
        _check_hardware_item(report, active_cfg),
        git_item,
        uv_item,
        _check_local_runtime_item(report, active_cfg),
        llmfit_item,
        ide_item,
        proxy_item,
        repo_item,
    ]
    if plugin_item := _check_antigravity_plugin_item(report):
        checks.append(plugin_item)
    if auth_warn := _check_runtime_auth_warning(active_cfg):
        checks.append(auth_warn)
    if config_item:
        checks.append(config_item)
    healthy = all(c["status"] != "MISSING" for c in checks)
    return checks, healthy


def render_doctor_report(console: Console, report: MachineReport, checks: list[dict]) -> None:
    table = Table(title=f"ai-wrap doctor ({report.os_name} / recommended profile: {report.recommended_profile})")
    table.add_column("Check", style="bold")
    table.add_column("Status")
    table.add_column("Detail")
    colors = {"PASS": "green", "WARN": "yellow", "MISSING": "red"}
    for item in checks:
        col = colors.get(item["status"], "white")
        table.add_row(rich_escape(item["name"]), f"[{col}]{item['status']}[/{col}]", rich_escape(item["detail"]))
    console.print(table)

    fixes = [item for item in checks if item.get("fix")]
    if fixes:
        console.print("\n[bold]Suggested next actions / optional installs:[/bold]")
        for item in fixes:
            console.print(f"  - [dim]{rich_escape(item['name'])}:[/dim] {rich_escape(item['fix'])}")


def _pick_model(
    console: Console,
    role: str,
    choices: list[ModelChoice],
    *,
    interactive: bool,
) -> str:
    default_tag = choices[0].ollama_tag
    if not interactive:
        return default_tag
    sources = "/".join(dict.fromkeys(c.source for c in choices))
    console.print(f"\n[bold]Select {role} model[/bold] (source: {sources}):")
    for idx, ch in enumerate(choices, start=1):
        star = " [green]* default[/green]" if ch.recommended else ""
        installed = " [cyan](installed)[/cyan]" if ch.installed else ""
        console.print(
            f"  [{idx}] {rich_escape(ch.ollama_tag)}  "
            f"[dim]({ch.fit_level}, {ch.run_mode}, ~{ch.est_size_gb:.1f}GB)[/dim]{installed}{star}"
        )
    raw = typer.prompt(f"Choose 1-{len(choices)} or enter custom Ollama tag", default="1").strip()
    if raw.isdigit() and 1 <= int(raw) <= len(choices):
        return choices[int(raw) - 1].ollama_tag
    return raw or default_tag


def _maybe_install_ollama(console: Console, report: MachineReport, *, interactive: bool, dry_run: bool) -> bool:
    if report.ollama.binary_found or report.ollama.reachable:
        return False
    cmd = report.install_commands["ollama"]
    console.print(f"\n[yellow]Ollama not detected.[/yellow] Install command: [bold]{rich_escape(cmd)}[/bold]")
    if not interactive or dry_run:
        return False
    if not typer.confirm("Run the Ollama installer now?", default=False):
        return False
    if os.name == "nt":
        proc = subprocess.run(["winget", "install", "--exact", "--id", "Ollama.Ollama"], check=False)
    elif report.os_name == "Darwin":
        proc = subprocess.run(["brew", "install", "ollama"], check=False)
    else:
        proc = subprocess.run(["sh", "-c", "curl -fsSL https://ollama.com/install.sh | sh"], check=False)
    return proc.returncode == 0


def _make_pull_callback(status: Any, tag: str) -> Callable[[str, int, int], None]:
    def _cb(state_msg: str, completed: int, total: int) -> None:
        if total > 0:
            pct = min(100, int(completed * 100 / total))
            status.update(f"Pulling {tag}: {state_msg} ({pct}%)")
        elif state_msg:
            status.update(f"Pulling {tag}: {state_msg}")

    return _cb


def _pull_missing_models(
    console: Console,
    report: MachineReport,
    chosen_tags: list[str],
    *,
    interactive: bool,
    dry_run: bool,
    pull_models: bool | None,
) -> list[str]:
    if not report.ollama.reachable:
        return []
    installed = {canonical_ollama_tag(name) for name in report.ollama.models}
    missing = [t for t in dict.fromkeys(chosen_tags) if canonical_ollama_tag(t) not in installed]
    if not missing:
        return []
    should_pull = (
        pull_models
        if pull_models is not None
        else (
            True
            if not interactive
            else typer.confirm(f"Pull missing Ollama model(s): {', '.join(missing)}?", default=True)
        )
    )
    if not should_pull or dry_run:
        return []
    pulled: list[str] = []
    with OllamaClient(base_url=report.ollama.base_url) as client:
        for tag in missing:
            with console.status(f"Pulling {tag} from Ollama...") as status:
                try:
                    client.pull_model(tag, on_progress=_make_pull_callback(status, tag))
                    pulled.append(tag)
                except OllamaError as exc:
                    console.print(f"[red]Failed to pull {tag}:[/red] {rich_escape(str(exc))}")
    return pulled


_HOOK_LABELS = {
    "antigravity_hooks": "Antigravity",
    "claude_code_hooks": "Claude Code",
    "cursor_hooks": "Cursor",
    "codex_hooks": "Codex CLI",
}


def _default_codex_hooks_path() -> Path:
    raw = os.environ.get("CODEX_HOME", "").strip()
    codex_dir = Path(raw).expanduser() if raw else Path.home() / ".codex"
    return codex_dir / "hooks.json"


def _visible(text: object) -> str:
    """`text` with control, format and unpaired surrogate characters shown as `\\xNN` / `\\uNNNN` escapes."""
    out: list[str] = []
    for char in str(text):
        if unicodedata.category(char) in {"Cc", "Cf", "Cs", "Zl", "Zp"}:
            code = ord(char)
            out.append(f"\\x{code:02x}" if code < 0x100 else f"\\u{code:04x}" if code < 0x10000 else f"\\U{code:08x}")
        else:
            out.append(char)
    return "".join(out)


def _change_line(console: Console, res: dict, label: str, target: object, *, dry_run: bool) -> None:
    where = f"{rich_escape(_visible(label))} -> {rich_escape(_visible(target))}"
    if res.get("changed", True):
        verb = "Would update" if dry_run else "Updated"
        console.print(f"  [green]{verb}[/green] {where}", soft_wrap=True)
    else:
        console.print(f"  [dim]Unchanged[/dim] {where}", soft_wrap=True)


def _confirm_and_wire_hook(
    console: Console,
    *,
    prompt: str,
    label: str,
    target_path: Path,
    wire_fn: Callable[..., dict],
    interactive: bool,
    write_ide: bool,
    dry_run: bool,
    tip: str = "",
) -> dict | None:
    confirm = typer.confirm(prompt, default=True) if interactive else write_ide
    if not confirm:
        return None
    res = wire_fn(target_path, dry_run=dry_run)
    _change_line(console, res, label, target_path, dry_run=dry_run)
    if tip and res.get("changed", True) and not dry_run:
        console.print(f"  [dim]{tip}[/dim]")
    return res


def _hook_target(ide_id: str, config_path: Path) -> tuple[Path, str, str, str] | None:
    """(hooks file, label, tip, kind) for IDEs whose hooks live in one JSON file."""
    if ide_id == "claude_code":
        return config_path.parent / ".claude" / "settings.json", "Claude Code SessionStart/Stop hooks", "", "claude"
    if ide_id == "cursor":
        return config_path.parent / "hooks.json", "Cursor sessionStart/stop hooks", "", "cursor"
    if ide_id == "codex":
        tip = "Tip: run /hooks inside Codex CLI to review and trust newly installed hooks."
        return config_path, "Codex CLI SessionStart/Stop hooks", tip, "claude"
    return None


def _hooks_wired(ide_id: str, config_path: Path) -> bool:
    """True when ai-wrap's hooks (or, for Antigravity, its plugin) are already installed for this IDE."""
    if ide_id == "antigravity":
        return (config_path.parent / "plugins" / "ai-wrap" / "plugin.json").is_file()
    target = _hook_target(ide_id, config_path)
    return target is not None and hooks_present(target[0], target[3])


def _wire_hooks_for_ide(
    console: Console,
    ide_id: str,
    config_path: Path,
    *,
    interactive: bool,
    write_ide: bool,
    dry_run: bool,
    wired_mcp: bool,
    shell_guard: bool = False,
) -> dict | None:
    if ide_id == "antigravity":
        prompt = "Install Antigravity lifecycle hooks plugin (auto SessionStart/Stop handoffs)?"
        confirm = typer.confirm(prompt, default=True) if interactive else write_ide
        if not confirm:
            return None
        res = wire_antigravity_plugin(
            config_path.parent / "plugins",
            include_mcp=not wired_mcp,
            shell_guard=shell_guard,
            dry_run=dry_run,
        )
        _change_line(console, res, "Antigravity hooks plugin", res["path"], dry_run=dry_run)
        return res
    target = _hook_target(ide_id, config_path)
    if target is None:
        return None
    target_path, label, tip, kind = target
    wire_fn: Callable[..., dict]
    if ide_id == "claude_code":
        wire_fn = partial(wire_claude_hooks, shell_guard=shell_guard)
    else:
        wire_fn = wire_cursor_hooks if kind == "cursor" else wire_codex_hooks
    return _confirm_and_wire_hook(
        console,
        prompt=f"Install {label} ({target_path})?",
        label=label,
        target_path=target_path,
        wire_fn=wire_fn,
        interactive=interactive,
        write_ide=write_ide,
        dry_run=dry_run,
        tip=tip,
    )


def _print_skipped(console: Console, name: str, exc: Exception) -> None:
    console.print(
        f"  [yellow]Skipped[/yellow] {rich_escape(_visible(name))}: {rich_escape(_visible(exc))}", soft_wrap=True
    )


def _confirm_mcp(ide: Any, *, interactive: bool, write_ide: bool, is_repo: bool) -> bool:
    if interactive:
        default_yes = ide.id == "vscode" and is_repo
        suffix = " (not a git repo)" if ide.id == "vscode" and not is_repo else ""
        return typer.confirm(f"Configure ai-wrap MCP for {ide.name} ({ide.config_path}){suffix}?", default=default_yes)
    return write_ide and (ide.id != "vscode" or is_repo)


def _wire_mcp_for_ide(
    console: Console,
    ide: Any,
    root: Path,
    *,
    interactive: bool,
    write_ide: bool,
    dry_run: bool,
    is_repo: bool,
    only_wired: bool,
) -> dict | None:
    if not supports_mcp_wiring(ide.id):
        return None
    path = Path(ide.config_path)
    if only_wired:
        confirmed = mcp_entry_present(ide.id, path)
    else:
        confirmed = _confirm_mcp(ide, interactive=interactive, write_ide=write_ide, is_repo=is_repo)
    if not confirmed:
        return None
    res = wire_ide_mcp(ide.id, root, config_path=path, dry_run=dry_run)
    _change_line(console, res, ide.name, ide.config_path, dry_run=dry_run)
    return res


def _plugin_mcp_config(config_path: Path) -> Path:
    return config_path.parent / "plugins" / "ai-wrap" / "mcp_config.json"


def _note_not_wired(ide: Any, not_wired: list[str], *, mcp_done: bool, hooks_done: bool) -> None:
    """Add the parts of `ide` that ai-wrap did not wire (and did not skip) to the refresh hint."""
    hook_capable = ide.id == "antigravity" or _hook_target(ide.id, Path(ide.config_path)) is not None
    parts = (("MCP", supports_mcp_wiring(ide.id), mcp_done), ("hooks", hook_capable, hooks_done))
    missing = [part for part, capable, done in parts if capable and not done]
    if missing and len(missing) == sum(capable for _part, capable, _done in parts):
        not_wired.append(ide.name)
    else:
        not_wired.extend(f"{ide.name} {part}" for part in missing)


def _wire_one_ide(
    console: Console,
    ide: Any,
    root: Path,
    *,
    interactive: bool,
    write_ide: bool,
    dry_run: bool,
    is_repo: bool,
    shell_guard: bool,
    only_wired: bool,
    not_wired: list[str],
) -> list[dict]:
    """Wire one IDE's MCP entry and hooks; an unreadable config is reported and skipped, never fatal."""
    results: list[dict] = []
    config_path = Path(ide.config_path)
    mcp_res: dict | None = None
    mcp_skipped = False
    try:
        mcp_res = _wire_mcp_for_ide(
            console,
            ide,
            root,
            interactive=interactive,
            write_ide=write_ide,
            dry_run=dry_run,
            is_repo=is_repo,
            only_wired=only_wired,
        )
    except (ValueError, OSError) as exc:
        _print_skipped(console, ide.name, exc)
        mcp_skipped = True
    if mcp_res:
        results.append(mcp_res)

    hooks_wired = True
    hooks_skipped = False
    wired_mcp = mcp_res is not None
    try:
        if only_wired:
            hooks_wired = _hooks_wired(ide.id, config_path)
            if ide.id == "antigravity":
                # an installed plugin keeps (or lacks) its own MCP config as it is
                wired_mcp = not _plugin_mcp_config(config_path).is_file()
        hook_res = (
            _wire_hooks_for_ide(
                console,
                ide.id,
                config_path,
                interactive=interactive,
                write_ide=write_ide,
                dry_run=dry_run,
                wired_mcp=wired_mcp,
                shell_guard=shell_guard,
            )
            if hooks_wired
            else None
        )
    except (ValueError, OSError) as exc:
        _print_skipped(console, ide.name, exc)
        hook_res = None
        hooks_skipped = True
    if hook_res:
        results.append(hook_res)
    if only_wired:
        mcp_done = mcp_res is not None or mcp_skipped
        if ide.id == "antigravity" and _plugin_mcp_config(config_path).is_file():
            mcp_done = True  # the plugin carries its own MCP config
        _note_not_wired(ide, not_wired, mcp_done=mcp_done, hooks_done=hooks_wired or hooks_skipped)
    return results


def _wire_detected_ides(
    console: Console,
    root: Path,
    report: MachineReport,
    *,
    interactive: bool,
    write_ide: bool,
    dry_run: bool,
    shell_guard: bool = False,
    only_wired: bool = False,
) -> list[dict]:
    detected = [i for i in report.ides if i.detected]
    if not detected:
        console.print("\n[dim]No IDEs auto-detected. Run `ai-wrap mcp config` anytime for snippets.[/dim]")
        return []
    is_repo = gitinfo.is_git_repo(root)
    wired: list[dict] = []
    not_wired: list[str] = []
    for ide in detected:
        wired.extend(
            _wire_one_ide(
                console,
                ide,
                root,
                interactive=interactive,
                write_ide=write_ide,
                dry_run=dry_run,
                is_repo=is_repo,
                shell_guard=shell_guard,
                only_wired=only_wired,
                not_wired=not_wired,
            )
        )
    if not_wired:
        names = rich_escape(_visible(", ".join(not_wired)))
        console.print(
            f"[dim]Left alone (not wired by ai-wrap yet): {names}. "
            "Run `ai-wrap setup` to choose which IDEs to wire.[/dim]",
            soft_wrap=True,
        )
    return wired


def _configure_ollama_step(
    console: Console,
    report: MachineReport,
    *,
    interactive: bool,
    dry_run: bool,
    no_ollama: bool,
    use_llmfit: bool | None,
    pull_models: bool | None,
) -> tuple[dict[str, str], list[str]]:
    profile_name = report.recommended_profile
    if no_ollama:
        if not dry_run:
            save_profile_selection(profile_name)
        return {}, []
    if interactive and not report.tools.get("llmfit"):
        tip = report.install_commands["llmfit"]
        console.print(f"[dim]Tip: install llmfit for expanded model benchmarking: {tip}[/dim]")
    _maybe_install_ollama(console, report, interactive=interactive, dry_run=dry_run)
    choices = recommend_models(report, use_llmfit=use_llmfit)
    selected = {
        role: _pick_model(console, role, choices[role], interactive=interactive)
        for role in ("router", "coder", "embed")
    }
    if not dry_run:
        save_profile_selection(
            profile_name,
            router=selected["router"],
            coder=selected["coder"],
            embed_model=selected["embed"],
            ollama_base_url=report.ollama.base_url,
        )
        console.print(f"\n[green]Saved[/green] profile '{profile_name}' in global config.toml")
    pulled = _pull_missing_models(
        console,
        report,
        list(selected.values()),
        interactive=interactive,
        dry_run=dry_run,
        pull_models=pull_models,
    )
    return selected, pulled


def _bootstrap_repo_step(console: Console, resolved: Path, *, interactive: bool, dry_run: bool) -> bool:
    initialized = False
    is_repo = gitinfo.is_git_repo(resolved)
    if not context_dir(resolved).is_dir():
        if interactive:
            prompt = (
                f"Initialize .ai-context/ in {resolved}?"
                if is_repo
                else f"Initialize .ai-context/ in {resolved} (not a git repository)?"
            )
            do_init = typer.confirm(prompt, default=is_repo)
        else:
            do_init = is_repo
            if not is_repo:
                console.print(
                    "[dim]Skipping .ai-context/ init (not a git repository); run `ai-wrap init` inside a repo.[/dim]"
                )
        if do_init and not dry_run:
            init_context(resolved)
            initialized = True
            console.print(f"[green]Initialized[/green] {context_dir(resolved)}")
    if context_dir(resolved).is_dir() and interactive and not dry_run:
        if typer.confirm("Write gitignored IDE rule shims (.claude/.cursor via .git/info/exclude)?", default=False):
            sync_ide_shims(resolved)
        if typer.confirm("Install non-blocking post-commit staleness hook?", default=False):
            install_post_commit_hook(resolved)
    return initialized


def _resolve_effective_shell_guard(shell_guard: bool | None, *, dry_run: bool) -> bool:
    """The shell-guard setting to wire with. A global config that cannot be loaded raises `ConfigError`."""
    configured = load_global_config().setup.shell_guard
    if shell_guard is None:
        return configured
    if not dry_run:
        set_shell_guard(shell_guard)
    return shell_guard


def _try_toggle(console: Console, label: str, toggle: Callable[[], dict]) -> dict | None:
    """Run one IDE's toggle; an unreadable file is reported and skipped (None), never fatal."""
    try:
        return toggle()
    except (ValueError, OSError) as exc:
        _print_skipped(console, label, exc)
        return None


def _toggle_ide_files(console: Console, *, enabled: bool, dry_run: bool) -> tuple[list[dict], bool, bool]:
    """Apply the toggle to the wired IDEs: (results, hooks are installed somewhere, a file was skipped)."""
    home = Path.home()
    results: list[dict] = []
    installed = False
    skipped = False
    plugins_dir = home / ".gemini" / "config" / "plugins"
    if (plugins_dir / "ai-wrap" / "plugin.json").is_file():
        installed = True
        agy_res = _try_toggle(
            console,
            "Antigravity",
            lambda: wire_antigravity_plugin(plugins_dir, include_mcp=False, shell_guard=enabled, dry_run=dry_run),
        )
        skipped = agy_res is None
        results.extend([agy_res] if agy_res is not None else [])
    claude_settings = home / ".claude" / "settings.json"
    if claude_settings.is_file():
        claude_res = _try_toggle(
            console,
            "Claude Code",
            lambda: wire_claude_hooks(claude_settings, shell_guard=enabled, dry_run=dry_run, pre_tool_only=True),
        )
        skipped = skipped or claude_res is None
        if claude_res is not None:
            installed = installed or bool(claude_res["hooks_installed"])
            results.append(claude_res)
    return results, installed, skipped


def _apply_shell_guard_toggle(console: Console, *, enabled: bool, dry_run: bool, skip_ide: bool = False) -> dict:
    load_global_config()  # an unusable global config stops here, before anything is written
    if not dry_run:
        set_shell_guard(enabled)
    saved = "Would save" if dry_run else "Saved"
    if skip_ide:
        console.print(f"{saved} shell_guard = {enabled}; IDE files left unchanged (--skip-ide).")
        return {"shell_guard": enabled, "wired_hooks": [], "healthy": True, "dry_run": dry_run}
    wired_hooks, installed, skipped = _toggle_ide_files(console, enabled=enabled, dry_run=dry_run)
    if not installed and not skipped and not any(item["changed"] for item in wired_hooks):
        console.print(
            f"{saved} shell_guard = {enabled}. ai-wrap hooks are not installed in any IDE, so no IDE file changed; "
            "run `ai-wrap setup` to install them."
        )
        return {"shell_guard": enabled, "wired_hooks": [], "healthy": True, "dry_run": dry_run}
    verb = "Would update" if dry_run else "Updated"
    state_label = "enabled" if enabled else "disabled"
    console.print(f"[green]{verb}[/green] shell_guard = {enabled} ({state_label})")
    for item in wired_hooks:
        _change_line(console, item, item["ide"], item["path"], dry_run=dry_run)
    return {"shell_guard": enabled, "wired_hooks": wired_hooks, "healthy": True, "dry_run": dry_run}


def _refresh_ide_integrations(
    console: Console,
    resolved: Path,
    *,
    dry_run: bool,
    shell_guard: bool | None,
) -> dict:
    effective_guard = _resolve_effective_shell_guard(shell_guard, dry_run=dry_run)
    report = probe_machine(resolved, check_ollama=False)
    wired_ides = _wire_detected_ides(
        console,
        resolved,
        report,
        interactive=False,
        write_ide=True,
        dry_run=dry_run,
        shell_guard=effective_guard,
        only_wired=True,
    )
    try:
        final_cfg = load_global_config()
    except ConfigError:
        final_cfg = None
    checks, healthy = build_doctor_checks(resolved, report, final_cfg)
    console.print("")
    render_doctor_report(console, report, checks)
    return {"refreshed_ide": True, "wired_ides": wired_ides, "healthy": healthy, "dry_run": dry_run}


def run_setup_wizard(
    root: Path,
    *,
    console: Console,
    yes: bool = False,
    dry_run: bool = False,
    no_ollama: bool = False,
    use_llmfit: bool | None = None,
    write_ide: bool = False,
    skip_ide: bool = False,
    pull_models: bool | None = None,
    remove_hooks: bool = False,
    refresh_ide: bool = False,
    shell_guard: bool | None = None,
) -> dict:
    """Guided machine scan, model selection (llmfit/builtin), config write, and per-IDE wiring."""
    resolved = root.resolve()
    if remove_hooks:
        removed = remove_ide_hooks(
            antigravity_plugins_dir=Path.home() / ".gemini" / "config" / "plugins",
            claude_settings_path=Path.home() / ".claude" / "settings.json",
            cursor_hooks_path=Path.home() / ".cursor" / "hooks.json",
            codex_hooks_path=_default_codex_hooks_path(),
            dry_run=dry_run,
        )
        verb = "Would remove" if dry_run else "Removed"
        for item in removed:
            if item.get("error"):
                _print_skipped(console, _HOOK_LABELS.get(item["ide"], item["ide"]), ValueError(item["error"]))
            elif item.get("changed", True):
                console.print(f"  [yellow]{verb}[/yellow] {item['ide']} ({item['path']})")
            else:
                console.print(f"  [dim]Unchanged[/dim] {item['ide']} ({item['path']})")
        if not removed:
            console.print("[dim]No installed ai-wrap IDE hooks found.[/dim]")
        return {"removed_hooks": removed, "healthy": True, "dry_run": dry_run}
    if refresh_ide:
        return _refresh_ide_integrations(console, resolved, dry_run=dry_run, shell_guard=shell_guard)
    if shell_guard is not None and not write_ide and pull_models is None and not no_ollama:
        return _apply_shell_guard_toggle(console, enabled=shell_guard, dry_run=dry_run, skip_ide=skip_ide)
    interactive = sys.stdin.isatty() and not yes and not dry_run
    report = probe_machine(resolved, check_ollama=not no_ollama)

    gpus_text = ", ".join(f"{g.name} ({g.usable_vram_gb:.1f}GB)" for g in report.gpus) or "CPU-only"
    llmfit_text = "available" if report.tools.get("llmfit") else "not found (using built-in scorer)"
    console.print(
        Panel(
            f"[bold]OS:[/bold] {report.os_name} {report.arch} | [bold]RAM:[/bold] {report.total_ram_gb:.1f} GB\n"
            f"[bold]GPU:[/bold] {rich_escape(gpus_text)}\n"
            f"[bold]Recommended profile:[/bold] {report.recommended_profile} | [bold]llmfit:[/bold] {llmfit_text}",
            title="ai-wrap Machine Scan",
        )
    )

    selected_models, pulled = _configure_ollama_step(
        console,
        report,
        interactive=interactive,
        dry_run=dry_run,
        no_ollama=no_ollama,
        use_llmfit=use_llmfit,
        pull_models=pull_models,
    )
    effective_guard = _resolve_effective_shell_guard(shell_guard, dry_run=dry_run)
    repo_initialized = _bootstrap_repo_step(console, resolved, interactive=interactive, dry_run=dry_run)
    wired_ides = (
        []
        if skip_ide
        else _wire_detected_ides(
            console,
            resolved,
            report,
            interactive=interactive,
            write_ide=write_ide,
            dry_run=dry_run,
            shell_guard=effective_guard,
        )
    )

    try:
        final_cfg = load_global_config()
    except ConfigError:
        final_cfg = None
    final_report = probe_machine(resolved, check_ollama=not no_ollama, cfg=final_cfg) if not dry_run else report
    checks, healthy = build_doctor_checks(resolved, final_report, final_cfg)
    console.print("")
    render_doctor_report(console, final_report, checks)
    return {
        "profile": report.recommended_profile,
        "selected_models": selected_models,
        "pulled_models": pulled,
        "repo_initialized": repo_initialized,
        "wired_ides": wired_ides,
        "healthy": healthy,
        "dry_run": dry_run,
    }
