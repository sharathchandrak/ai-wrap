"""CLI commands for usage/quota monitoring, context budgeting, and lean history (D5-safe)."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import NoReturn

import typer
from rich.console import Console
from rich.markup import escape as rich_escape
from rich.panel import Panel
from rich.table import Table

from aiorch.compress.ollama_client import OllamaError
from aiorch.config import ConfigError, load_global_config, resolve_runtime_url, save_local_runtime
from aiorch.state.archive import DEFAULT_KEEP_DECISIONS, DEFAULT_KEEP_STEPS, archive_context
from aiorch.state.brief import build_handoff_prompt
from aiorch.state.context_budget import DEFAULT_CONTEXT_WINDOW, analyze_context_budget
from aiorch.state.ide_sync import ensure_default_shims
from aiorch.state.store import StateError, context_dir, shim_lock, update_state
from aiorch.system.clipboard import copy_to_clipboard
from aiorch.system.models import probe_local_models, switch_profile_models
from aiorch.telemetry.db import clear_cooldown, list_active_cooldowns, set_cooldown
from aiorch.telemetry.history import (
    diff_checkpoint,
    format_history_csv,
    get_checkpoint,
    prune_history,
    query_history,
    restore_checkpoint,
)
from aiorch.telemetry.usage import log_manual_usage, sync_claude_code_usage, usage_report

console = Console()
usage_app = typer.Typer(
    help="Multi-window quota, spend, and runaway-loop monitor.",
    invoke_without_command=True,
)
context_app = typer.Typer(
    help="Measure .ai-context/, working set, repo map, and IDE shim token footprint.",
    invoke_without_command=True,
)
history_app = typer.Typer(
    help="Query, diff, restore, and prune local telemetry & handoff history.",
    invoke_without_command=True,
)


def _render_usage_report(rep: dict) -> None:
    tot = rep["totals"]
    console.print(
        f"[bold]Usage ({rep['since']}, grouped by {rep['group_by']}):[/bold] "
        f"{tot['requests']} req(s) | {tot['total_tokens']:,} tok | est. ${tot['est_cost_usd']:.4f}"
    )
    if rep["breakdown"]:
        tbl = Table(show_header=True)
        tbl.add_column(rep["group_by"].title(), style="bold")
        tbl.add_column("Reqs", justify="right")
        tbl.add_column("Tokens", justify="right")
        tbl.add_column("Est. USD", justify="right")
        for row in rep["breakdown"]:
            tbl.add_row(
                rich_escape(row["key"]),
                str(row["requests"]),
                f"{row['total_tokens']:,}",
                f"${row['est_cost_usd']:.4f}",
            )
        console.print(tbl)
    if rep["windows"]:
        wtbl = Table(title="Quota Windows")
        wtbl.add_column("Pool", style="bold")
        wtbl.add_column("Window")
        wtbl.add_column("Used / Cap", justify="right")
        wtbl.add_column("Pct", justify="right")
        wtbl.add_column("Reset")
        for w in rep["windows"]:
            pct = round(w["ratio"] * 100, 1)
            wtbl.add_row(
                rich_escape(w["name"]),
                w["window"],
                f"{w['used']} / {w['cap']} {w['unit']}",
                f"{pct}%",
                rich_escape(w["reset_hint"]),
            )
        console.print(wtbl)
    for alert in rep["runaway_alerts"]:
        console.print(
            f"[red]Runaway alert:[/red] {rich_escape(alert['project'])} / {rich_escape(alert['provider'])} "
            f"({rich_escape(alert['client_tag'])}) — {alert['requests']} reqs, "
            f"{alert['total_tokens']:,} tok in {alert['window_minutes']}m"
        )


def _render_context_report(rep: dict) -> None:
    console.print(
        f"[bold]Context Footprint:[/bold] {rep['total_tokens']:,} / {rep['window_tokens']:,} tok "
        f"({rep['utilization_pct']}%)"
    )
    tbl = Table(show_header=True)
    tbl.add_column("Source", style="bold")
    tbl.add_column("Category")
    tbl.add_column("Tokens", justify="right")
    for item in rep["items"][:12]:
        suffix = " [red](missing)[/red]" if item["missing"] else ""
        tbl.add_row(rich_escape(item["name"]) + suffix, item["category"], f"{item['tokens']:,}")
    console.print(tbl)
    for warn in rep["warnings"]:
        console.print(f"[yellow]WARN:[/yellow] {rich_escape(warn)}")


def _printable(text: str) -> str:
    """`text`, with the arrow spelled `->` when the terminal's encoding cannot show it."""
    try:
        text.encode(getattr(sys.stdout, "encoding", None) or "utf-8")
    except (UnicodeEncodeError, LookupError):
        return text.replace("\u2192", "->")
    return text


def _render_context_archive(rep: dict) -> None:
    prefix = "[DRY RUN] " if rep.get("dry_run") else ""
    d_res = rep.get("decisions")
    s_res = rep.get("completed_steps")
    if d_res is not None:
        console.print(
            f"{prefix}[bold]Decisions:[/bold] archived {d_res['archived_count']} (kept {d_res['kept_count']}) | "
            f"{d_res['before_tokens']:,} -> {d_res['after_tokens']:,} tok "
            f"(saved {d_res['tokens_saved']:,} tok) -> {rich_escape(d_res['archive_path'])}"
        )
        if d_res.get("duplicates_merged"):
            console.print(f"{prefix}Merged {d_res['duplicates_merged']} identical duplicate(s)")
        if d_res.get("renumbered"):
            console.print(f"{prefix}Renumbered: {_printable(', '.join(d_res['renumbered']))}")
    if s_res is not None:
        console.print(
            f"{prefix}[bold]Completed Steps:[/bold] archived {s_res['archived_count']} (kept {s_res['kept_count']}) | "
            f"HANDOFF {s_res['before_handoff_tokens']:,} -> {s_res['after_handoff_tokens']:,} tok, "
            f"STATE {s_res['before_state_tokens']:,} -> {s_res['after_state_tokens']:,} tok "
            f"(saved {s_res['tokens_saved']:,} tok) -> {rich_escape(s_res['archive_path'])}"
        )
    console.print(f"{prefix}[green]Total estimated context tokens saved:[/green] {rep['total_tokens_saved']:,}")


def _render_history_table(rows: list[dict], kind: str, since: str) -> None:
    if not rows:
        console.print("[dim]No history entries found for that filter.[/dim]")
        return
    tbl = Table(title=f"ai-wrap history ({kind}, since {since})")
    tbl.add_column("Kind", style="bold")
    tbl.add_column("ID", justify="right")
    tbl.add_column("Time (UTC)")
    tbl.add_column("Provider")
    tbl.add_column("Status")
    tbl.add_column("Tokens", justify="right")
    tbl.add_column("Summary")
    for r in rows:
        tbl.add_row(
            r["kind"],
            str(r["id"]),
            r["ts"][:19].replace("T", " "),
            rich_escape(r["provider"]),
            rich_escape(r["status"]),
            f"{r['tokens']:,}" if r["tokens"] else "-",
            rich_escape(r["summary"][:60]),
        )
    console.print(tbl)


@usage_app.callback()
def usage_main(
    ctx: typer.Context,
    path: Path = typer.Option(Path("."), help="Repository root."),
    by: str = typer.Option("provider", "--by", help="Group by: provider | project | subscription | model | client."),
    since: str = typer.Option("24h", "--since", help="Lookback window: 15m | 1h | 5h | 24h | 7d | 30d | all."),
    include_local: bool = typer.Option(
        False, "--include-local", help="Include repo-local proxy failover requests alongside cloud usage."
    ),
    as_json: bool = typer.Option(False, "--json", help="Emit JSON usage report."),
) -> None:
    if ctx.invoked_subcommand is not None:
        return
    try:
        rep = usage_report(path.resolve(), group_by=by, since=since, include_local=include_local)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None
    if as_json:
        print(json.dumps(rep, indent=2, default=str))
        return
    _render_usage_report(rep)


@usage_app.command("sync")
def usage_sync_cmd(
    claude_dir: Path | None = typer.Option(None, "--claude-dir", help="Override ~/.claude directory."),
    as_json: bool = typer.Option(False, "--json", help="Emit JSON summary."),
) -> None:
    """Import local Claude Code JSONL token metadata (zero prompts stored)."""
    res = sync_claude_code_usage(claude_dir=claude_dir)
    if as_json:
        print(json.dumps(res, indent=2))
        return
    console.print(
        f"[green]Synced[/green] {res['events_imported']} event(s) "
        f"({res['tokens_imported']:,} tok) from {res['files_scanned']} file(s)."
    )


@usage_app.command("log")
def usage_log_cmd(
    subscription: str = typer.Argument(..., help="Subscription or pool name (e.g. claude_pro, cursor)."),
    tokens: int = typer.Option(0, "--tokens", "-t", help="Token count to record."),
    cost: float = typer.Option(0.0, "--cost", "-c", help="Estimated USD/credit spend."),
    project: str = typer.Option("", "--project", "-p", help="Project name attribution."),
    model: str = typer.Option("", "--model", "-m", help="Optional model name."),
) -> None:
    """Record a manual subscription/credit check-in locally."""
    try:
        row_id = log_manual_usage(subscription, tokens=tokens, cost_usd=cost, project=project, model=model)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None
    console.print(f"[green]Logged[/green] usage entry #{row_id} for {subscription}.")


@context_app.callback()
def context_cmd(
    ctx: typer.Context,
    path: Path = typer.Option(Path("."), help="Repository root."),
    window: int = typer.Option(DEFAULT_CONTEXT_WINDOW, "--window", "-w", help="Target context window size."),
    as_json: bool = typer.Option(False, "--json", help="Emit JSON context footprint report."),
) -> None:
    """Measure .ai-context/, working set, repo map, and IDE shim token footprint."""
    if ctx.invoked_subcommand is not None:
        return
    try:
        rep = analyze_context_budget(path.resolve(), window_tokens=window)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None
    if as_json:
        print(json.dumps(rep, indent=2))
        return
    _render_context_report(rep)


@context_app.command("archive")
def context_archive_cmd(
    path: Path = typer.Option(Path("."), help="Repository root."),
    keep_decisions: int = typer.Option(
        DEFAULT_KEEP_DECISIONS, "--keep-decisions", help="Active D-NNNN entries to retain."
    ),
    keep_steps: int = typer.Option(DEFAULT_KEEP_STEPS, "--keep-steps", help="Recent completed steps to retain."),
    decisions_only: bool = typer.Option(False, "--decisions-only", help="Only archive DECISIONS.md entries."),
    steps_only: bool = typer.Option(False, "--steps-only", help="Only archive completed steps."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview archive counts and savings without writing."),
    renumber: bool = typer.Option(
        False,
        "--renumber",
        help="Give entries that share an ID with a different entry the next free ID instead of stopping.",
    ),
    as_json: bool = typer.Option(False, "--json", help="Emit JSON archive summary."),
) -> None:
    """Archive old DECISIONS.md entries and completed steps into `.ai-context/archive/`."""
    if decisions_only and steps_only:
        console.print("[red]Choose either --decisions-only or --steps-only, not both.[/red]")
        raise typer.Exit(1)
    try:
        rep = archive_context(
            path.resolve(),
            keep_decisions=keep_decisions,
            keep_steps=keep_steps,
            include_decisions=not steps_only,
            include_steps=not decisions_only,
            dry_run=dry_run,
            renumber=renumber,
        )
    except (StateError, ValueError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None
    if as_json:
        print(json.dumps(rep, indent=2))
        return
    _render_context_archive(rep)


@history_app.callback()
def history_main(
    ctx: typer.Context,
    path: Path = typer.Option(Path("."), help="Repository root."),
    kind: str = typer.Option("all", "--kind", "-k", help="Filter: all | handoff | request | compression."),
    provider: str | None = typer.Option(None, "--provider", help="Filter by provider."),
    since: str = typer.Option("7d", "--since", help="Lookback window: 1h | 24h | 7d | 30d | all."),
    limit: int = typer.Option(30, "--limit", "-n", help="Max rows to display."),
    as_json: bool = typer.Option(False, "--json", help="Emit JSON rows."),
    as_csv: bool = typer.Option(False, "--csv", help="Emit CSV rows."),
) -> None:
    if ctx.invoked_subcommand is not None:
        return
    try:
        rows = query_history(path.resolve(), kind=kind, provider=provider, since=since, limit=limit)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None
    if as_json:
        print(json.dumps(rows, indent=2, default=str))
        return
    if as_csv:
        print(format_history_csv(rows), end="")
        return
    _render_history_table(rows, kind, since)


@history_app.command("show")
def history_show_cmd(
    checkpoint_id: int = typer.Argument(..., help="Handoff checkpoint ID."),
    path: Path = typer.Option(Path("."), help="Repository root."),
) -> None:
    """Print the stored HANDOFF.md snapshot for a handoff checkpoint."""
    ckpt = get_checkpoint(path.resolve(), checkpoint_id)
    if ckpt is None:
        console.print(f"[red]Handoff checkpoint #{checkpoint_id} not found.[/red]")
        raise typer.Exit(1)
    print(ckpt["handoff_md"])


@history_app.command("diff")
def history_diff_cmd(
    checkpoint_id: int = typer.Argument(..., help="Handoff checkpoint ID."),
    path: Path = typer.Option(Path("."), help="Repository root."),
) -> None:
    """Show unified diff between a handoff checkpoint and current HANDOFF.md."""
    try:
        print(diff_checkpoint(path.resolve(), checkpoint_id))
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None


@history_app.command("restore")
def history_restore_cmd(
    checkpoint_id: int = typer.Argument(..., help="Handoff checkpoint ID."),
    path: Path = typer.Option(Path("."), help="Repository root."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation prompt."),
) -> None:
    """Restore .ai-context/SESSION_STATE.json and HANDOFF.md from a checkpoint."""
    resolved = path.resolve()
    if sys.stdin.isatty() and not yes and not typer.confirm(f"Restore handoff checkpoint #{checkpoint_id}?"):
        console.print("Aborted.")
        return
    try:
        res = restore_checkpoint(resolved, checkpoint_id)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None
    console.print(f"[green]Restored[/green] checkpoint #{res['restored_id']} ({res['ts']}).")


@history_app.command("prune")
def history_prune_cmd(
    path: Path = typer.Option(Path("."), help="Repository root."),
    older_than: str = typer.Option("30d", "--older-than", help="Delete entries older than e.g. 7d, 30d, all."),
    repo_only: bool = typer.Option(False, "--repo-only", help="Do not prune global quota_events."),
    metrics_only: bool = typer.Option(
        False,
        "--metrics-only",
        help="Prune telemetry metrics & captures only, preserving handoff checkpoints.",
    ),
) -> None:
    """Prune old local telemetry & handoff checkpoints."""
    try:
        counts = prune_history(
            path.resolve(),
            older_than=older_than,
            include_global=not repo_only,
            metrics_only=metrics_only,
        )
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None
    summary = ", ".join(f"{k}={v}" for k, v in counts.items())
    console.print(f"[green]Pruned[/green] ({older_than}): {summary}")


_DURATION_RE = re.compile(r"^\s*(\d+)\s*([smhd]?)\s*$", re.IGNORECASE)
_COMPOUND_HM_RE = re.compile(r"^\s*(?:(\d+)\s*h)?\s*(?:(\d+)\s*m)?\s*$", re.IGNORECASE)
_UNIT_SECONDS = {"": 60, "s": 1, "m": 60, "h": 3600, "d": 86400}


def parse_duration_seconds(raw: str) -> int:
    """Parse durations like 90s, 30m, 5h, 2h30m, 1d (bare integers default to minutes)."""
    match = _DURATION_RE.match(raw)
    if match:
        qty = int(match.group(1))
        unit = match.group(2).lower()
        seconds = qty * _UNIT_SECONDS[unit]
    else:
        hm = _COMPOUND_HM_RE.match(raw)
        if not hm or (hm.group(1) is None and hm.group(2) is None):
            raise typer.BadParameter(f"Invalid duration '{raw}'. Expected e.g. 90s, 30m, 5h, 2h30m, 1d.")
        hours = int(hm.group(1) or 0)
        mins = int(hm.group(2) or 0)
        seconds = (hours * 60 + mins) * 60
    if seconds <= 0:
        raise typer.BadParameter("Duration must be positive.")
    return seconds


def _maybe_distill_diff(resolved: Path, warnings: list[str], *, as_json: bool) -> None:
    from aiorch.compress.diff_compressor import run_diff_compression
    from aiorch.compress.ollama_client import OllamaError
    from aiorch.compress.service import OFFLINE_NOTE_PREFIX, CompressorInputError, render_handoff_brief

    try:
        outcome = run_diff_compression(resolved, write_capture_file=False)
        brief = render_handoff_brief(outcome)
        update_state(
            resolved, lambda state: setattr(state, "ai_brief", brief), refresh_git=False, trigger="resume-distill"
        )
    except (OllamaError, CompressorInputError, StateError) as exc:
        msg = f"Local diff distillation skipped: {exc}"
        warnings.append(msg)
        if not as_json:
            console.print(f"[yellow]{rich_escape(msg)}[/yellow]")
        return
    extra = [*outcome.fidelity_warnings, *(n for n in outcome.notes if n.startswith(OFFLINE_NOTE_PREFIX))]
    for msg in extra:
        warnings.append(msg)
        if not as_json:
            console.print(f"[yellow]{rich_escape(msg)}[/yellow]")


def _sync_for_resume(resolved: Path, *, distill: bool, warnings: list[str], as_json: bool) -> list[str]:
    try:
        update_state(resolved, None, trigger="resume")
        if distill:
            _maybe_distill_diff(resolved, warnings, as_json=as_json)
        with shim_lock(resolved):
            return ensure_default_shims(resolved)
    except (StateError, TimeoutError) as exc:
        warnings.append(str(exc))
        return []


def _render_resume_cli(
    brief: str, refreshed_shims: list[str], active_cd: list[dict[str, str]], clip_status: str
) -> None:
    if active_cd:
        cd_desc = ", ".join(f"{c['provider']} (until {c['until'][:19]}Z)" for c in active_cd)
        console.print(f"[yellow]Active cooldowns:[/yellow] {rich_escape(cd_desc)}")
    if refreshed_shims:
        console.print(f"[green]Refreshed shims:[/green] {', '.join(refreshed_shims)}")
    if clip_status:
        console.print(f"[dim]Clipboard: {rich_escape(clip_status)}[/dim]")
    console.print(Panel(rich_escape(brief), title="Cross-IDE Resume Brief"))


def resume_cmd(
    path: Path = typer.Option(Path("."), help="Repository root."),
    distill: bool = typer.Option(False, "--distill", help="Run local Ollama diff distillation into ai_brief."),
    cooldown: str | None = typer.Option(
        None, "--cooldown", help="Mark a subscription/provider as cooled down (e.g. antigravity, cline, claude)."
    ),
    duration: str = typer.Option("5h", "--for", help="Cooldown duration (e.g. 30m, 5h, 24h)."),
    clear_cd: str | None = typer.Option(None, "--clear-cooldown", help="Clear cooldown for a subscription/provider."),
    copy: bool = typer.Option(False, "--copy", help="Copy compact resume brief to clipboard (or fallback file)."),
    as_json: bool = typer.Option(False, "--json", help="Emit machine-readable JSON output."),
) -> None:
    """Sync handoff + IDE shims, optionally mark a cooldown, and print a compact cross-IDE resume brief."""
    resolved = path.resolve()
    warnings: list[str] = []
    if cooldown:
        set_cooldown(resolved, cooldown.strip(), parse_duration_seconds(duration), "manual_resume")
    if clear_cd:
        clear_cooldown(resolved, clear_cd.strip())

    has_ctx = context_dir(resolved).is_dir()
    refreshed_shims = _sync_for_resume(resolved, distill=distill, warnings=warnings, as_json=as_json) if has_ctx else []
    brief = build_handoff_prompt(resolved, include_warm=True)
    active_cd = list_active_cooldowns()
    clip_status = ""
    if copy:
        fallback = context_dir(resolved) / "local" / "resume_prompt.txt" if has_ctx else None
        _, clip_status = copy_to_clipboard(brief, fallback_file=fallback)

    if as_json:
        print(
            json.dumps(
                {
                    "root": str(resolved),
                    "has_context": has_ctx,
                    "refreshed_shims": refreshed_shims,
                    "active_cooldowns": active_cd,
                    "clipboard": clip_status or None,
                    "warnings": warnings,
                    "brief": brief,
                },
                indent=2,
            )
        )
        return
    _render_resume_cli(brief, refreshed_shims, active_cd, clip_status)


models_app = typer.Typer(
    help="Inspect and configure local runtime endpoints and models.",
    no_args_is_help=False,
)


def _emit_models_error(exc: Exception, *, as_json: bool) -> NoReturn:
    if as_json:
        print(json.dumps({"ok": False, "error": str(exc)}))
    else:
        Console(stderr=True).print(f"[red]{exc}[/red]")
    raise typer.Exit(1) from None


def _render_models_inventory(inv: dict[str, object]) -> None:
    cfg = dict(inv.get("configured") or {})  # type: ignore[arg-type]
    backend = str(inv.get("backend") or "ollama")
    endpoint = str(inv.get("base_url") or inv.get("ollama_base_url") or "(disabled)")
    embed_backend = str(inv.get("embed_backend") or "disabled")
    embed_url = str(inv.get("embed_base_url") or "")
    embed_desc = embed_backend if not embed_url else f"{embed_backend} ({embed_url})"
    if backend == "none":
        status_line = "disabled"
    elif inv.get("reachable"):
        status_line = "reachable"
    else:
        status_line = f"offline ({inv.get('error') or 'skipped'})"
    console.print(
        f"[bold]Profile:[/bold] {inv['active_profile']} ({inv['profile_source']})"
        f" | [bold]Backend:[/bold] {backend} | [bold]URL:[/bold] {endpoint} ({status_line})"
        f" | [bold]Embed:[/bold] {embed_desc}"
    )
    table = Table(show_header=True, header_style="bold")
    table.add_column("Role")
    table.add_column("Configured")
    table.add_row("router", str(cfg.get("router", "")))
    table.add_row("coder", str(cfg.get("coder", "")))
    table.add_row("heavy", str(cfg.get("heavy", "")))
    table.add_row("embed_model", str(cfg.get("embed_model", "")))
    console.print(table)
    installed = list(inv.get("installed") or [])  # type: ignore[arg-type]
    loaded = list(inv.get("loaded") or [])  # type: ignore[arg-type]
    console.print(f"Installed: {', '.join(installed) or '(none)'} | Loaded: {', '.join(loaded) or '(none)'}")


@models_app.callback(invoke_without_command=True)
def models_cmd(
    ctx: typer.Context,
    path: Path = typer.Option(Path("."), help="Repository root."),
    as_json: bool = typer.Option(False, "--json", help="Emit JSON for scripting."),
    no_ollama: bool = typer.Option(False, "--no-ollama", help="Skip live Ollama check."),
) -> None:
    """Show configured profile model slots and optionally probe installed Ollama tags."""
    if ctx.invoked_subcommand is not None:
        return
    try:
        inv = probe_local_models(path.resolve(), check_ollama=not no_ollama)
    except ConfigError as exc:
        _emit_models_error(exc, as_json=as_json)
    if as_json:
        print(json.dumps(inv, indent=2))
        return
    _render_models_inventory(inv)


@models_app.command("set")
def models_set_cmd(
    path: Path = typer.Option(Path("."), help="Repository root."),
    profile: str | None = typer.Option(None, "--profile", help="Target hardware profile to update."),
    router: str | None = typer.Option(None, "--router", help="Model tag for router slot."),
    coder: str | None = typer.Option(None, "--coder", help="Model tag for coder slot."),
    heavy: str | None = typer.Option(None, "--heavy", help="Model tag for heavy slot (CLI/TOML-only)."),
    embed: str | None = typer.Option(None, "--embed", help="Model tag for embed_model slot."),
    force: bool = typer.Option(False, "--force", help="Skip Ollama installed-tag check."),
    as_json: bool = typer.Option(False, "--json", help="Emit JSON for scripting."),
) -> None:
    """Update one or more model slots in global config without changing default_profile."""
    try:
        res = switch_profile_models(
            path.resolve(),
            router=router,
            coder=coder,
            heavy=heavy,
            embed_model=embed,
            profile_name=profile,
            verify_installed=not force,
            set_default=False,
        )
    except (ConfigError, OllamaError) as exc:
        _emit_models_error(exc, as_json=as_json)
    if as_json:
        print(json.dumps(res, indent=2))
        return
    updated_items = ", ".join(f"{k}={v}" for k, v in dict(res["updated"]).items())  # type: ignore[arg-type]
    console.print(f"[green]Updated profile {res['profile']}:[/green] {updated_items}")
    if res.get("cache_notice"):
        console.print(f"[yellow]{res['cache_notice']}[/yellow]")


@models_app.command("runtime")
def models_runtime_cmd(
    path: Path = typer.Option(Path("."), help="Repository root."),
    backend: str | None = typer.Option(None, "--backend", help="ollama | openai_compat | none"),
    url: str | None = typer.Option(None, "--url", help="Base URL for openai_compat runtime ('' to clear)."),
    api_key_env: str | None = typer.Option(None, "--api-key-env", help="Env var name for bearer token ('' to clear)."),
    embed_backend: str | None = typer.Option(None, "--embed-backend", help="same | ollama | openai_compat | disabled"),
    embed_url: str | None = typer.Option(None, "--embed-url", help="Split embedding base URL ('' to clear)."),
    as_json: bool = typer.Option(False, "--json", help="Emit JSON for scripting."),
) -> None:
    """Show or update `[local_runtime]` backend, endpoints, and split embedding settings."""
    del path
    mutating = any(v is not None for v in (backend, url, api_key_env, embed_backend, embed_url))
    try:
        if mutating:
            save_local_runtime(
                backend=backend,
                base_url=url,
                api_key_env=api_key_env,
                embed_backend=embed_backend,
                embed_base_url=embed_url,
            )
        cfg = load_global_config()
    except ConfigError as exc:
        _emit_models_error(exc, as_json=as_json)

    lr = cfg.local_runtime
    payload: dict[str, object] = {
        "backend": lr.backend,
        "base_url": resolve_runtime_url(cfg),
        "api_key_env": lr.api_key_env,
        "embed_backend": lr.embed_backend,
        "embed_base_url": lr.embed_base_url,
    }
    if mutating:
        payload = {"ok": True, **payload}
    if as_json:
        print(json.dumps(payload, indent=2))
        return
    prefix = "[green]Updated local_runtime:[/green] " if mutating else ""
    console.print(
        f"{prefix}backend={payload['backend']} | url={payload['base_url'] or '(disabled)'}"
        f" | api_key_env={payload['api_key_env'] or '(none)'}"
        f" | embed_backend={payload['embed_backend']}"
        f" | embed_base_url={payload['embed_base_url'] or '(inherit)'}"
    )


def register_monitor_commands(app: typer.Typer, _console: Console) -> None:
    """Attach `usage`, `context`, `history`, `resume`, and `models` commands to the root Typer app."""
    del _console
    app.add_typer(context_app, name="context")
    app.command("resume")(resume_cmd)
    app.add_typer(usage_app, name="usage")
    app.add_typer(history_app, name="history")
    app.add_typer(models_app, name="models")
