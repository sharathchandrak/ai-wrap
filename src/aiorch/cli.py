"""ai-wrap command-line interface (Phase 1 commands)."""

from __future__ import annotations

import sys
from pathlib import Path

import typer
from rich.console import Console
from rich.markup import escape as rich_escape
from rich.panel import Panel

from aiorch import __version__
from aiorch.cache.semantic import DEFAULT_CACHE_THRESHOLD, cache_stats, clear_cache, lookup_qa, store_qa
from aiorch.cli_monitors import register_monitor_commands
from aiorch.compress.diff_compressor import run_diff_compression
from aiorch.compress.log_compressor import run_log_compression
from aiorch.compress.ollama_client import OllamaError
from aiorch.compress.service import (
    CompressionOutcome,
    CompressorInputError,
    render_compression_output,
    render_handoff_brief,
)
from aiorch.config import ConfigError, load_global_config, resolve_embed_runtime, set_global_preset, write_global_config
from aiorch.state import gitinfo
from aiorch.state.gitinfo import GitError
from aiorch.state.ide_sync import SHIM_TARGETS, IdeSyncError, clean_ide_shims, sync_ide_shims
from aiorch.state.repomap import DEFAULT_BUDGET_TOKENS, build_repo_map
from aiorch.state.schema import SessionState, Stack, WorkingSetEntry
from aiorch.state.store import (
    HOOK_MARKER,
    StateError,
    handoff_path,
    init_context,
    install_post_commit_hook,
    load_state,
    state_fingerprint,
    update_state,
    validate_context,
)
from aiorch.state.tier0 import available_checks, run_check
from aiorch.status import status_report
from aiorch.system.ide_wire import resolve_mcp_command
from aiorch.system.probe import probe_machine
from aiorch.system.wizard import build_doctor_checks, render_doctor_report, run_setup_wizard
from aiorch.telemetry.db import roi_summary

app = typer.Typer(
    name="ai-wrap",
    help="Local-first AI workflow orchestration: repo state, Ollama compression, MCP server, and optional proxy.",
    no_args_is_help=True,
    add_completion=False,
)
handoff_app = typer.Typer(help="Handoff protocol commands.", no_args_is_help=True)
app.add_typer(handoff_app, name="handoff")
console = Console()
register_monitor_commands(app, console)


def _version_callback(value: bool) -> None:
    if value:
        print(f"ai-wrap {__version__}")
        raise typer.Exit()


@app.callback()
def main_callback(
    version: bool = typer.Option(
        False,
        "--version",
        "-V",
        help="Show the installed ai-wrap version and exit.",
        callback=_version_callback,
        is_eager=True,
    ),
) -> None:
    """Local-first AI workflow orchestration CLI."""


def _load_or_exit(root: Path) -> SessionState:
    try:
        return load_state(root)
    except StateError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc


_STACK_ALIASES: dict[str, Stack] = {
    "ts": Stack.TS_NEXT,
    "js": Stack.TS_NEXT,
    "node": Stack.TS_NEXT,
    "typescript": Stack.TS_NEXT,
    "py": Stack.PYTHON,
}


def _resolve_stack_option(raw: str | None) -> Stack | None:
    if not raw:
        return None
    norm = raw.strip().lower()
    if norm in _STACK_ALIASES:
        return _STACK_ALIASES[norm]
    try:
        return Stack(norm)
    except ValueError:
        raise typer.BadParameter(
            f"Unknown stack '{raw}'. Choose ts-next (or ts/js/node), python, mixed, or generic."
        ) from None


@app.command()
def init(
    path: Path = typer.Option(Path("."), help="Repository root."),
    stack: str | None = typer.Option(
        None, help="Stack preset: ts-next (aliases: ts, js, node) | python | mixed | generic (default: auto-detect)."
    ),
    name: str | None = typer.Option(None, help="Project name (default: directory name)."),
    global_config: bool = typer.Option(False, "--global", help="Write machine-global config only."),
) -> None:
    """Scaffold .ai-context/ in a repo, or the machine-global config with --global."""
    if global_config:
        config_path, created = write_global_config()
        verb = "Wrote" if created else "Kept existing"
        console.print(f"[green]{verb}[/green] {config_path}")
        return
    stack_enum = _resolve_stack_option(stack)
    root = path.resolve()
    result = init_context(root, name=name, stack=stack_enum)
    for item in result["created"]:
        console.print(f"  [green]created[/green] .ai-context/{item}")
    for item in result["kept"]:
        console.print(f"  [yellow]kept[/yellow]    .ai-context/{item} (human-owned, not overwritten)")
    console.print("\nNext: [bold]ai-wrap handoff update[/bold] to set the objective, then [bold]ai-wrap status[/bold].")


@app.command()
def status(
    path: Path = typer.Option(Path("."), help="Repository root."),
    as_json: bool = typer.Option(False, "--json", help="Emit machine-readable JSON status."),
) -> None:
    """Show current objective, working set, blockers and handoff staleness."""
    import json

    root = path.resolve()
    if as_json:
        try:
            report = status_report(root)
        except ConfigError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from None
        print(json.dumps(report, indent=2, default=str))
        return
    state = _load_or_exit(root)
    obj = rich_escape(state.current_objective) if state.current_objective else "[dim]not set[/dim]"
    nxt = rich_escape(state.next_action) if state.next_action else "[dim]not set[/dim]"
    body = [
        f"[bold]Objective:[/bold] {obj}",
        f"[bold]Next action:[/bold] {nxt}",
        f"[bold]Branch:[/bold] {rich_escape(state.branch or 'n/a')}  "
        f"[bold]Updated:[/bold] {state.updated_at:%Y-%m-%d %H:%M} UTC",
        f"[bold]Working set:[/bold] {len(state.active_working_set)} entr(ies)  "
        f"[bold]Known issues:[/bold] {len(state.known_issues)}  "
        f"[bold]Completed steps:[/bold] {len(state.completed_steps)}",
    ]
    for issue in state.known_issues:
        body.append(f"  [red]-[/red] {rich_escape(issue)}")
    console.print(Panel("\n".join(body), title=f"{state.project.name} ({state.project.stack.value})"))

    if not gitinfo.is_git_repo(root):
        console.print("[dim]Not a git repository — staleness check skipped.[/dim]")
        return
    since = gitinfo.commits_since(root, state.head_sha)
    dirty = gitinfo.changed_files(root)
    if since:
        console.print(
            f"[yellow]STALE:[/yellow] {len(since)} commit(s) since last handoff update. "
            "Run [bold]ai-wrap handoff update[/bold]."
        )
    else:
        console.print("[green]Handoff is fresh[/green] (HEAD matches last update).")
    console.print(f"Working tree: {len(dirty)} uncommitted change(s), captured in HANDOFF.md.")
    roi = roi_summary(root)
    if roi:
        console.print(f"[dim]Local compression: {roi}[/dim]")


def _parse_working_set_entry(raw: str) -> WorkingSetEntry:
    start = 2 if len(raw) >= 2 and raw[1] == ":" and raw[0].isalpha() else 0
    idx = raw.find(":", start)
    if idx == -1:
        return WorkingSetEntry(path=raw.strip(), purpose="")
    return WorkingSetEntry(path=raw[:idx].strip(), purpose=raw[idx + 1 :].strip())


def _append_unique_items(existing: list[str], additions: list[str] | None) -> list[str]:
    if not additions:
        return existing
    result = list(existing)
    seen = set(result)
    for item in additions:
        val = item.strip()
        if val and val not in seen:
            result.append(val)
            seen.add(val)
    return result


def _apply_handoff_list_flags(
    state: SessionState,
    *,
    guardrails: list[str] | None,
    add_guardrails: list[str] | None,
    clear_guardrails: bool,
    working_set: list[str] | None,
    clear_working_set: bool,
    issues: list[str] | None,
    add_issues: list[str] | None,
    clear_issues: bool,
) -> None:
    if clear_guardrails:
        state.guardrails = []
    elif guardrails is not None:
        state.guardrails = [g.strip() for g in guardrails if g.strip()]
    state.guardrails = _append_unique_items(state.guardrails, add_guardrails)
    if clear_working_set:
        state.active_working_set = []
    elif working_set is not None:
        entries = [_parse_working_set_entry(item) for item in working_set if item.strip()]
        state.active_working_set = [e for e in entries if e.path]
    if clear_issues:
        state.known_issues = []
    elif issues is not None:
        state.known_issues = [i.strip() for i in issues if i.strip()]
    state.known_issues = _append_unique_items(state.known_issues, add_issues)


# Fields `handoff update` can replace, with the names its overlap note uses.
_HANDOFF_FIELD_LABELS = (
    ("current_objective", "objective"),
    ("next_action", "next action"),
    ("guardrails", "guardrails"),
    ("active_working_set", "working set"),
    ("known_issues", "known issues"),
)
_HANDOFF_MERGE_NOTE = "Another session updated the handoff while this command ran; its changes were kept."


def _value_to_set(interactive: bool, label: str, flag: str | None, saved: str) -> str | None:
    """The flag value, or in an interactive run the answer when it differs from the value the prompt started from."""
    if not interactive:
        return flag
    answer = typer.prompt(label, default=flag if flag is not None else saved)
    return answer if answer != saved else None


def _changed_meanwhile(read: SessionState, current: SessionState, replaced: dict[str, bool]) -> list[str]:
    """Labels of the fields this command replaces that another session changed after `read` was loaded."""
    return [
        label
        for name, label in _HANDOFF_FIELD_LABELS
        if replaced[name] and getattr(current, name) != getattr(read, name)
    ]


def _print_concurrent_note(overlaps: list[str], changed_since_read: bool) -> None:
    if overlaps:
        console.print(
            f"[yellow]Note:[/yellow] another session also changed {', '.join(overlaps)} while this command ran; "
            "your value was saved.",
            soft_wrap=True,
        )
    elif changed_since_read:
        console.print(f"[dim]{_HANDOFF_MERGE_NOTE}[/dim]", soft_wrap=True)


@handoff_app.command("update")
def handoff_update(
    path: Path = typer.Option(Path("."), help="Repository root."),
    objective: str | None = typer.Option(None, "--objective", "-o", help="Set the current objective."),
    next_action: str | None = typer.Option(None, "--next-action", "-n", help="Set the immediate next action."),
    guardrail: list[str] | None = typer.Option(
        None, "--guardrail", "-g", help="Set architectural guardrails (repeatable; replaces existing)."
    ),
    add_guardrail: list[str] | None = typer.Option(
        None, "--add-guardrail", help="Append architectural guardrail(s) without replacing existing ones (repeatable)."
    ),
    clear_guardrails: bool = typer.Option(False, "--clear-guardrails", help="Clear all architectural guardrails."),
    working_set: list[str] | None = typer.Option(
        None,
        "--working-set",
        "-w",
        help="Set active working set as PATH or PATH:PURPOSE (repeatable; replaces existing).",
    ),
    clear_working_set: bool = typer.Option(False, "--clear-working-set", help="Clear the active working set."),
    issue: list[str] | None = typer.Option(None, "--issue", help="Set known issues (repeatable; replaces existing)."),
    add_issue: list[str] | None = typer.Option(
        None, "--add-issue", help="Append known issue(s) without replacing existing ones (repeatable)."
    ),
    clear_issues: bool = typer.Option(False, "--clear-issues", help="Clear all known issues."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Non-interactive: accept auto updates."),
    no_commits: bool = typer.Option(False, "--no-commits", help="Do not append new commits to completed steps."),
) -> None:
    """Refresh git facts, apply the given fields and re-render HANDOFF.md; fields you do not set keep their latest
    saved values.
    """
    root = path.resolve()
    read_fingerprint = state_fingerprint(root)
    read = _load_or_exit(root)
    interactive = sys.stdin.isatty() and not yes
    new_objective = _value_to_set(interactive, "Current objective", objective, read.current_objective)
    new_next_action = _value_to_set(interactive, "Immediate next action", next_action, read.next_action)
    append = not no_commits
    if interactive and append:
        append = typer.confirm("Append new commits to completed steps?", default=True)
    replaced = {
        "current_objective": new_objective is not None,
        "next_action": new_next_action is not None,
        "guardrails": clear_guardrails or guardrail is not None,
        "active_working_set": clear_working_set or working_set is not None,
        "known_issues": clear_issues or issue is not None,
    }
    overlaps: list[str] = []

    def apply_fields(state: SessionState) -> None:
        overlaps.clear()  # this can run again on a newer state
        overlaps.extend(_changed_meanwhile(read, state, replaced))
        if new_objective is not None:
            state.current_objective = new_objective
        if new_next_action is not None:
            state.next_action = new_next_action
        _apply_handoff_list_flags(
            state,
            guardrails=guardrail,
            add_guardrails=add_guardrail,
            clear_guardrails=clear_guardrails,
            working_set=working_set,
            clear_working_set=clear_working_set,
            issues=issue,
            add_issues=add_issue,
            clear_issues=clear_issues,
        )

    try:
        result = update_state(root, apply_fields, append_commits=append, expected_fingerprint=read_fingerprint)
    except StateError as exc:
        console.print(f"[red]{rich_escape(str(exc))}[/red]")
        raise typer.Exit(1) from exc
    console.print(
        f"[green]Updated[/green] {handoff_path(root)}\n"
        f"  {result.appended} commit(s) appended to completed steps | "
        f"{len(result.state.working_tree_changes)} working tree change(s) captured."
    )
    _print_concurrent_note(overlaps, result.changed_since_read)


@app.command()
def preset(
    name: str | None = typer.Argument(
        None, help="Routing preset: max_quality | balanced | quota_saver (omit to print current)."
    ),
) -> None:
    """View or persist the active routing preset in ~/.ai-wrap/config.toml."""
    if name is None:
        try:
            console.print(load_global_config().routing.preset)
        except ConfigError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from None
        return
    try:
        path = set_global_preset(name.strip())
    except ConfigError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None
    console.print(f"[green]Preset set[/green] to {name.strip()} ({path})")


@app.command("map")
def repo_map_cmd(
    path: Path = typer.Option(Path("."), help="Repository root."),
    budget: int = typer.Option(DEFAULT_BUDGET_TOKENS, "--budget", "-b", help="Approximate output token budget."),
    prefix: str | None = typer.Option(None, "--prefix", "-p", help="Filter to paths starting with this prefix."),
) -> None:
    """Print a compact structural symbol map of the repository (zero cloud calls)."""
    result = build_repo_map(path.resolve(), budget_tokens=budget, prefix=prefix)
    print(result.text)


@app.command("sync-ide")
def sync_ide_cmd(
    path: Path = typer.Option(Path("."), help="Repository root."),
    target: list[str] | None = typer.Option(
        None, "--target", "-t", help=f"IDE targets ({', '.join(SHIM_TARGETS)}). Repeatable."
    ),
    all_targets: bool = typer.Option(False, "--all", help="Sync all supported IDE shim targets."),
    no_exclude: bool = typer.Option(False, "--no-exclude", help="Skip adding shims to .git/info/exclude."),
    clean: bool = typer.Option(False, "--clean", help="Remove ai-wrap-managed IDE shims."),
    force: bool = typer.Option(False, "--force", help="Overwrite existing unmanaged shim files."),
) -> None:
    """Write gitignored IDE rule shims projecting .ai-context/ into Claude, Cursor, Cline, Copilot, or AGENTS.md."""
    resolved = path.resolve()
    chosen = list(SHIM_TARGETS) if all_targets else target
    try:
        if clean:
            res = clean_ide_shims(resolved, targets=chosen)
            for item in res["removed"]:
                console.print(f"  [yellow]removed[/yellow] {item}")
            for item in res["skipped"]:
                console.print(f"  [dim]kept unmanaged[/dim] {item}")
            if not res["removed"] and not res["skipped"]:
                console.print("[dim]No managed IDE shims found.[/dim]")
            return
        res = sync_ide_shims(resolved, targets=chosen, git_exclude=not no_exclude, force=force)
    except IdeSyncError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None
    for item in res["written"]:
        console.print(f"  [green]wrote[/green] {item}")
    if res["excluded"]:
        console.print("  [dim]registered shims in .git/info/exclude[/dim]")


@app.command()
def validate(path: Path = typer.Option(Path("."), help="Repository root.")) -> None:
    """Integrity-check .ai-context/ artifacts. Exit code 1 on any issue (hook/CI friendly)."""
    issues = validate_context(path.resolve())
    if issues:
        for issue in issues:
            console.print(f"[red]X[/red] {issue}")
        raise typer.Exit(1)
    console.print("[green]OK[/green] .ai-context/ is valid: schema OK, all 7 handoff sections present.")


@app.command()
def doctor(
    path: Path = typer.Option(Path("."), help="Repository root."),
    as_json: bool = typer.Option(False, "--json", help="Emit machine-readable diagnostic JSON."),
    no_ollama: bool = typer.Option(False, "--no-ollama", help="Skip live Ollama network probe."),
) -> None:
    """Inspect machine hardware, tools, Ollama models, detected IDEs, and repo health."""
    import json

    resolved = path.resolve()
    report = probe_machine(resolved, check_ollama=not no_ollama)
    checks, healthy = build_doctor_checks(resolved, report)
    if as_json:
        print(json.dumps({"machine": report.to_dict(), "checks": checks, "healthy": healthy}, indent=2))
    else:
        render_doctor_report(console, report, checks)
    if not healthy:
        raise typer.Exit(1)


@app.command()
def setup(
    path: Path = typer.Option(Path("."), help="Repository root."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Non-interactive: accept default hardware profile & models."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview scan and choices without writing."),
    no_ollama: bool = typer.Option(False, "--no-ollama", help="Subscription/cloud-IDE setup without Ollama."),
    use_llmfit: bool | None = typer.Option(
        None, "--use-llmfit/--no-use-llmfit", help="Prefer or disable llmfit when available."
    ),
    write_ide: bool = typer.Option(False, "--write-ide", help="With --yes, write detected IDE MCP configs."),
    skip_ide: bool = typer.Option(False, "--skip-ide", help="Skip IDE MCP configuration prompts."),
    pull_models: bool | None = typer.Option(None, "--pull-models/--no-pull-models", help="Pull missing Ollama models."),
    remove_hooks: bool = typer.Option(False, "--remove-hooks", help="Remove installed IDE lifecycle hooks."),
    refresh_ide: bool = typer.Option(
        False,
        "--refresh-ide",
        help="Refresh detected IDE MCP configs, hooks, and Antigravity plugin without changing models.",
    ),
    shell_guard: bool | None = typer.Option(
        None,
        "--shell-guard/--no-shell-guard",
        help="Enable or disable opt-in PreToolUse auto-compression hooks (Antigravity + Claude Code).",
    ),
) -> None:
    """Guided out-of-the-box setup: scan hardware, pick models, init repo, and wire IDEs."""
    result = run_setup_wizard(
        path.resolve(),
        console=console,
        yes=yes,
        dry_run=dry_run,
        no_ollama=no_ollama,
        use_llmfit=use_llmfit,
        write_ide=write_ide,
        skip_ide=skip_ide,
        pull_models=pull_models,
        remove_hooks=remove_hooks,
        refresh_ide=refresh_ide,
        shell_guard=shell_guard,
    )
    if not result["healthy"] and not dry_run:
        raise typer.Exit(1)


compress_app = typer.Typer(
    help="Deterministic-first compression with optional fidelity-verified local Ollama overlays (zero cloud calls).",
    no_args_is_help=True,
)
app.add_typer(compress_app, name="compress")
hook_app = typer.Typer(help="Optional git hook helpers.", no_args_is_help=True)
app.add_typer(hook_app, name="hook")


def _print_metrics(outcome: CompressionOutcome) -> None:
    s = outcome.stats
    ratio = (outcome.raw_est_tokens / outcome.emitted_est_tokens) if outcome.emitted_est_tokens else 0.0
    line = (
        f"{outcome.mode} | in~{outcome.raw_est_tokens:,} -> out~{outcome.emitted_est_tokens:,} tok "
        f"(saved {outcome.net_tokens_saved:,} tok, {ratio:.1f}x)"
    )
    if outcome.attempts > 0:
        line += (
            f" | {outcome.model} | ttft {s.ttft_ms / 1000:.2f}s | total {s.total_ms / 1000:.1f}s"
            f" | attempts {outcome.attempts}"
        )
    console.print(f"\n[dim]{rich_escape(line)}[/dim]")


_DETERMINISTIC_HELP = "Skip the local LLM overlay; emit only the deterministic skeleton."


@compress_app.command("diff")
def compress_diff_cmd(
    path: Path = typer.Option(Path("."), help="Repository root."),
    staged: bool = typer.Option(False, "--staged", help="Compress the staged diff (git diff --cached)."),
    ref: str | None = typer.Option(None, "--ref", help="Git ref range, e.g. HEAD~1..HEAD."),
    model: str | None = typer.Option(None, help="Override the profile's router model."),
    profile: str | None = typer.Option(None, "--profile", help="Override model profile (e.g. 6gb, 12gb)."),
    deterministic: bool = typer.Option(False, "--deterministic", help=_DETERMINISTIC_HELP),
) -> None:
    """Compress a git diff into a deterministic skeleton plus an optional fidelity-verified local-model overlay."""
    try:
        outcome = run_diff_compression(
            path.resolve(),
            staged=staged,
            ref=ref,
            model_override=model,
            profile_override=profile,
            deterministic=deterministic,
        )
    except (OllamaError, CompressorInputError, GitError, ConfigError) as exc:
        console.print(f"[red]{rich_escape(str(exc))}[/red]")
        raise typer.Exit(1) from None
    console.print(render_compression_output(outcome), markup=False, soft_wrap=True)
    _print_metrics(outcome)


def _read_stdin_utf8() -> str:
    if sys.stdin.isatty():
        print(
            "Reading log from stdin (press Ctrl+Z then Enter on Windows, or Ctrl+D on Unix)...",
            file=sys.stderr,
        )
    if hasattr(sys.stdin, "buffer"):
        return sys.stdin.buffer.read().decode("utf-8", errors="replace")
    return sys.stdin.read()


@compress_app.command("log")
def compress_log_cmd(
    source: Path = typer.Argument(..., help="Log file to analyze, or '-' to read stdin."),
    path: Path = typer.Option(Path("."), help="Repository root (for config/telemetry)."),
    model: str | None = typer.Option(None, help="Override the profile's router model."),
    profile: str | None = typer.Option(None, "--profile", help="Override model profile (e.g. 6gb, 12gb)."),
    deterministic: bool = typer.Option(False, "--deterministic", help=_DETERMINISTIC_HELP),
) -> None:
    """Compress a build/test log into a failure skeleton plus an optional fidelity-verified local-model overlay."""
    try:
        log_text = _read_stdin_utf8() if str(source) == "-" else source.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        console.print(f"[red]Cannot read log file {rich_escape(str(source))}: {rich_escape(str(exc))}[/red]")
        raise typer.Exit(1) from None
    try:
        outcome = run_log_compression(
            path.resolve(), log_text, model_override=model, profile_override=profile, deterministic=deterministic
        )
    except (OllamaError, CompressorInputError, ConfigError) as exc:
        console.print(f"[red]{rich_escape(str(exc))}[/red]")
        raise typer.Exit(1) from None
    console.print(render_compression_output(outcome), markup=False, soft_wrap=True)
    _print_metrics(outcome)


@handoff_app.command("generate")
def handoff_generate(
    path: Path = typer.Option(Path("."), help="Repository root."),
    ref: str | None = typer.Option(None, "--ref", help="Git ref range, e.g. HEAD~1..HEAD."),
    model: str | None = typer.Option(None, help="Override the profile's router model."),
    profile: str | None = typer.Option(None, "--profile", help="Override model profile (e.g. 6gb, 12gb)."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Store without interactive confirmation."),
    deterministic: bool = typer.Option(False, "--deterministic", help=_DETERMINISTIC_HELP),
) -> None:
    """Draft an AI Diff Brief from a diff and store it in HANDOFF.md.

    Human-owned fields are not modified. New commits are added to completed steps, and the brief lands in the
    auto-owned 'AI Diff Brief' section. Interactive runs preview and confirm first.
    """
    root = path.resolve()
    read_fingerprint = state_fingerprint(root)
    _load_or_exit(root)
    try:
        outcome = run_diff_compression(
            root,
            ref=ref,
            model_override=model,
            profile_override=profile,
            deterministic=deterministic,
            write_capture_file=False,
        )
    except (OllamaError, CompressorInputError, GitError, ConfigError) as exc:
        console.print(f"[red]{rich_escape(str(exc))}[/red]")
        raise typer.Exit(1) from None
    brief = render_handoff_brief(outcome)
    console.print(Panel(rich_escape(brief), title="AI Diff Brief - preview"))
    if sys.stdin.isatty() and not yes and not typer.confirm("Store this brief in HANDOFF.md?", default=True):
        console.print("Aborted; state unchanged.")
        return
    try:
        result = update_state(
            root, lambda state: setattr(state, "ai_brief", brief), expected_fingerprint=read_fingerprint
        )
    except StateError as exc:
        console.print(f"[red]{rich_escape(str(exc))}[/red]")
        raise typer.Exit(1) from exc
    console.print(
        f"[green]Stored[/green] AI Diff Brief in {handoff_path(root)} "
        f"({result.appended} new commit(s) added to completed steps)."
    )
    _print_concurrent_note([], result.changed_since_read)
    _print_metrics(outcome)


@hook_app.command("install")
def hook_install(path: Path = typer.Option(Path("."), help="Repository root.")) -> None:
    """Install a non-blocking post-commit staleness reminder (opt-in)."""
    try:
        installed, target = install_post_commit_hook(path.resolve())
    except GitError:
        console.print("[red]Not a git repository (cannot resolve hooks directory).[/red]")
        raise typer.Exit(1) from None
    if not installed:
        console.print("[yellow]Existing post-commit hook left untouched.[/yellow]")
        return
    console.print(f"[green]Installed[/green] {target} (non-blocking; always exits 0).")


@hook_app.command("remove")
def hook_remove(path: Path = typer.Option(Path("."), help="Repository root.")) -> None:
    """Remove the ai-wrap post-commit reminder (only if it carries our marker)."""
    try:
        target = gitinfo.git_path(path.resolve(), "hooks/post-commit")
    except GitError:
        console.print("Nothing to remove (not a git repository).")
        return
    if target.exists() and HOOK_MARKER in target.read_text(encoding="utf-8", errors="replace"):
        target.unlink()
        console.print(f"[green]Removed[/green] {target}")
    else:
        console.print("Nothing to remove (no ai-wrap hook installed).")


@app.command()
def serve(
    path: Path = typer.Option(Path("."), help="Repo root whose .ai-context/ drives handoff injection + telemetry."),
    host: str | None = typer.Option(None, help="Bind host (default 127.0.0.1; loopback only)."),
    port: int | None = typer.Option(None, help="Bind port (default 8787)."),
    profile: str | None = typer.Option(None, "--profile", help="Override model profile (e.g. 6gb, 12gb)."),
) -> None:
    """Run the OpenAI-compatible localhost failover proxy and status dashboard."""
    try:
        import uvicorn

        from aiorch.proxy.app import create_app
    except ImportError:
        console.print(
            "[red]The local proxy requires optional dependencies.[/red]\n"
            "Install with: [bold]pip install 'ai-wrap\\[proxy]'[/bold]"
            " or [bold]uv tool install 'ai-wrap\\[proxy]'[/bold]"
        )
        raise typer.Exit(1) from None

    try:
        cfg = load_global_config()
        if profile is not None:
            cfg.profile(profile)
            cfg.default_profile = profile
    except ConfigError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None
    bind_host = host or cfg.proxy.host
    bind_port = port if port is not None else cfg.proxy.port
    if bind_host not in ("127.0.0.1", "localhost", "::1"):
        console.print("[red]Refusing to bind a non-loopback host: the proxy is local-only by design.[/red]")
        raise typer.Exit(1)
    repo_root = path.resolve()
    if not (repo_root / ".ai-context").is_dir():
        console.print(
            f"[yellow]Warning:[/yellow] no .ai-context/ in {repo_root};"
            " handoff injection inactive until `ai-wrap init`."
        )
    application = create_app(repo_root, profile_override=profile)
    console.print(f"[green]ai-wrap proxy[/green] listening on http://{bind_host}:{bind_port} (Ctrl+C to stop)")
    uvicorn.run(application, host=bind_host, port=bind_port, log_level="warning")


@app.command("check")
def check_cmd(
    name: str | None = typer.Argument(None, help="Check name to run (omit or --list to show available checks)."),
    path: Path = typer.Option(Path("."), help="Repository root."),
    list_checks: bool = typer.Option(False, "--list", help="List available allowlisted checks."),
    compress_on_fail: bool = typer.Option(
        False, "--compress-on-fail", help="Add a fidelity-verified local-model digest of failure output."
    ),
) -> None:
    """Run an allowlisted deterministic Tier 0 check (zero cloud tokens)."""
    root = path.resolve()
    try:
        checks = available_checks(root)
    except ConfigError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None
    if list_checks or not name:
        if not checks:
            console.print("[dim]No checks configured for this stack (add [checks] in .ai-context/config.toml).[/dim]")
            return
        for cname, argv in sorted(checks.items()):
            console.print(f"  [bold]{cname}[/bold]: {' '.join(argv)}")
        return
    try:
        res = run_check(root, name, compress_on_fail=compress_on_fail)
    except (ValueError, ConfigError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None
    tag = "[green]PASS[/green]" if res.ok else f"[red]FAIL ({res.returncode})[/red]"
    console.print(f"{tag} {res.name} ({res.duration_ms} ms)")
    if res.output:
        console.print(res.output, markup=False)
    if res.compressed_digest:
        console.print(Panel(rich_escape(res.compressed_digest), title="AI Log Digest"))
    if not res.ok:
        raise typer.Exit(res.returncode or 1)


cache_app = typer.Typer(help="Local semantic Q&A cache (Ollama embeddings, zero cloud calls).", no_args_is_help=True)
app.add_typer(cache_app, name="cache")


@cache_app.command("stats")
def cache_stats_cmd(path: Path = typer.Option(Path("."), help="Repository root.")) -> None:
    """Show semantic cache entry count, hits, and active HEAD SHA."""
    s = cache_stats(path.resolve())
    sha = str(s["current_head_sha"])[:7] if s["current_head_sha"] else "n/a"
    console.print(
        f"Entries: {s['entries']} (fresh: {s['fresh_entries']}, scoped: {s['scoped_entries']})"
        f" | Total hits: {s['total_hits']} | HEAD: {sha}"
    )
    console.print(
        f"Active partition: {s['active_model']} ({s['prefix_scheme']})"
        f" — {s['active_partition_entries']} entries | Stale: {s['stale_entries']}"
    )


@cache_app.command("clear")
def cache_clear_cmd(
    path: Path = typer.Option(Path("."), help="Repository root."),
    namespace: str | None = typer.Option(None, help="Only clear entries in this namespace."),
    stale: bool = typer.Option(False, "--stale", help="Only delete entries that are stale."),
    model: str | None = typer.Option(None, "--model", help="Only delete entries for this embedding model tag."),
) -> None:
    """Delete cached semantic Q&A entries for this repository."""
    removed = clear_cache(path.resolve(), namespace=namespace, stale_only=stale, model=model)
    console.print(f"[green]Cleared[/green] {removed} cache entr(ies).")


def _embeddings_disabled() -> bool:
    try:
        return resolve_embed_runtime(load_global_config()) is None
    except ConfigError:
        return False


@cache_app.command("lookup")
def cache_lookup_cmd(
    question: str = typer.Argument(..., help="Question to look up in the semantic cache."),
    path: Path = typer.Option(Path("."), help="Repository root."),
    threshold: float = typer.Option(DEFAULT_CACHE_THRESHOLD, help="Minimum cosine similarity threshold (0-1)."),
    namespace: str = typer.Option("repo-qa", help="Cache namespace."),
    fresh_only: bool = typer.Option(False, "--fresh-only", help="Only return fresh (non-stale) entries."),
) -> None:
    """Look up a semantically similar cached Q&A entry for the repository."""
    try:
        resolved = path.resolve()
        if fresh_only:
            match = lookup_qa(resolved, question, threshold=threshold, namespace=namespace, include_stale=False)
        else:
            match = lookup_qa(resolved, question, threshold=threshold, namespace=namespace)
    except (OllamaError, ConfigError, ValueError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None
    if match is None:
        msg = "Cache miss (exact-match only; embeddings disabled)." if _embeddings_disabled() else "Cache miss."
        console.print(f"[dim]{msg}[/dim]")
        raise typer.Exit(1)
    console.print(f"[green]HIT[/green] (score={match.score:.4f}, hits={match.hits}):")
    if match.stale and match.stale_hint:
        console.print("[yellow]STALE:[/yellow] ", end="")
        console.print(match.stale_hint, markup=False)
    console.print(match.answer, markup=False)


@cache_app.command("store")
def cache_store_cmd(
    question: str = typer.Argument(..., help="Question text."),
    answer: str = typer.Argument(..., help="Verified answer text."),
    path: Path = typer.Option(Path("."), help="Repository root."),
    namespace: str = typer.Option("repo-qa", help="Cache namespace."),
    file: list[str] | None = typer.Option(
        None, "--file", "-f", help="Repo-relative file path this answer depends on (repeatable)."
    ),
) -> None:
    """Store a question/answer pair in the local semantic cache."""
    try:
        row_id = store_qa(path.resolve(), question, answer, namespace=namespace, related_files=file)
    except (OllamaError, ConfigError, ValueError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None
    suffix = " [dim](exact-match only; embeddings disabled)[/dim]" if _embeddings_disabled() else ""
    console.print(f"[green]Stored[/green] cache entry #{row_id}{suffix}.")


mcp_app = typer.Typer(help="MCP stdio server for IDE agents.", invoke_without_command=True)
app.add_typer(mcp_app, name="mcp")


@mcp_app.callback()
def mcp_main(
    ctx: typer.Context,
    path: Path = typer.Option(Path("."), help="Repository root served to MCP clients."),
) -> None:
    """Run the MCP stdio server. STDOUT carries JSON-RPC frames ONLY."""
    if ctx.invoked_subcommand is not None:
        return
    from aiorch.mcp.tools import build_server

    server = build_server(path.resolve())
    # Stdout hygiene: readiness/logging goes to stderr, protocol frames to stdout.
    print(f"ai-wrap MCP server ready on stdio (root={path.resolve()})", file=sys.stderr)
    server.serve_stdio()


@mcp_app.command("config")
def mcp_config(
    path: Path = typer.Option(Path("."), help="Repository root to expose via MCP."),
) -> None:
    """Print ready-to-paste MCP client configuration for VS Code, Cline, and Antigravity."""
    import json

    resolved = path.resolve()
    ws_cmd, ws_args = resolve_mcp_command(resolved, include_path=True)
    global_cmd, global_args = resolve_mcp_command(resolved, include_path=False)

    ws_base = {"command": ws_cmd, "args": ws_args}
    global_base = {"command": global_cmd, "args": global_args}
    console.print("[bold]VS Code (.vscode/mcp.json):[/bold]")
    console.print_json(json.dumps({"servers": {"ai-wrap": {**ws_base, "type": "stdio"}}}))
    console.print("\n[bold]Cline (cline_mcp_settings.json):[/bold]")
    console.print_json(json.dumps({"mcpServers": {"ai-wrap": global_base}}))
    console.print("\n[bold]Antigravity (~/.gemini/config/mcp_config.json):[/bold]")
    console.print_json(json.dumps({"mcpServers": {"ai-wrap": global_base}}))
    console.print(
        "\nRestart the IDE after editing. Tools: get_handoff, get_status, open_dashboard, get_repo_map,"
        " sync_ide, doctor, update_handoff, record_decision, compress_diff, compress_log, run_tier0,"
        " cache_lookup, cache_store, get_architecture, get_decisions."
    )
