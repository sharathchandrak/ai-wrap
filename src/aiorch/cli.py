"""ai-wrap command-line interface (Phase 1 commands)."""

from __future__ import annotations

import sys
from pathlib import Path

import typer
from rich.console import Console
from rich.panel import Panel

from aiorch.config import write_global_config
from aiorch.state import gitinfo
from aiorch.state.schema import SessionState, Stack
from aiorch.state.store import (
    StateError,
    handoff_path,
    init_context,
    load_state,
    refresh_git_facts,
    save_state,
    validate_context,
)

app = typer.Typer(
    name="ai-wrap",
    help="Local-first AI workflow orchestration: state & handoff protocol (Phase 1).",
    no_args_is_help=True,
    add_completion=False,
)
handoff_app = typer.Typer(help="Handoff protocol commands.", no_args_is_help=True)
app.add_typer(handoff_app, name="handoff")
console = Console()


def _load_or_exit(root: Path) -> SessionState:
    try:
        return load_state(root)
    except StateError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc


@app.command()
def init(
    path: Path = typer.Option(Path("."), help="Repository root."),
    stack: str | None = typer.Option(None, help="Stack preset: ts-next | python | mixed (default: auto-detect)."),
    name: str | None = typer.Option(None, help="Project name (default: directory name)."),
    global_config: bool = typer.Option(False, "--global", help="Write machine-global config only."),
) -> None:
    """Scaffold .ai-context/ in a repo, or the machine-global config with --global."""
    if global_config:
        config_path, created = write_global_config()
        verb = "Wrote" if created else "Kept existing"
        console.print(f"[green]{verb}[/green] {config_path}")
        return
    try:
        stack_enum = Stack(stack) if stack else None
    except ValueError:
        raise typer.BadParameter(f"Unknown stack '{stack}'. Choose ts-next, python or mixed.") from None
    root = path.resolve()
    result = init_context(root, name=name, stack=stack_enum)
    for item in result["created"]:
        console.print(f"  [green]created[/green] .ai-context/{item}")
    for item in result["kept"]:
        console.print(f"  [yellow]kept[/yellow]    .ai-context/{item} (human-owned, not overwritten)")
    console.print("\nNext: [bold]ai-wrap handoff update[/bold] to set the objective, then [bold]ai-wrap status[/bold].")


@app.command()
def status(path: Path = typer.Option(Path("."), help="Repository root.")) -> None:
    """Show current objective, working set, blockers and handoff staleness."""
    root = path.resolve()
    state = _load_or_exit(root)
    body = [
        f"[bold]Objective:[/bold] {state.current_objective or '[dim]not set[/dim]'}",
        f"[bold]Next action:[/bold] {state.next_action or '[dim]not set[/dim]'}",
        f"[bold]Branch:[/bold] {state.branch or 'n/a'}  [bold]Updated:[/bold] {state.updated_at:%Y-%m-%d %H:%M} UTC",
        f"[bold]Working set:[/bold] {len(state.active_working_set)} entr(ies)  "
        f"[bold]Known issues:[/bold] {len(state.known_issues)}  "
        f"[bold]Completed steps:[/bold] {len(state.completed_steps)}",
    ]
    for issue in state.known_issues:
        body.append(f"  [red]•[/red] {issue}")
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


@handoff_app.command("update")
def handoff_update(
    path: Path = typer.Option(Path("."), help="Repository root."),
    objective: str | None = typer.Option(None, "--objective", "-o", help="Set the current objective."),
    next_action: str | None = typer.Option(None, "--next-action", "-n", help="Set the immediate next action."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Non-interactive: accept auto updates."),
    no_commits: bool = typer.Option(False, "--no-commits", help="Do not append new commits to completed steps."),
) -> None:
    """Refresh git-derived facts and re-render HANDOFF.md. Human-owned text is preserved."""
    root = path.resolve()
    state = _load_or_exit(root)
    interactive = sys.stdin.isatty() and not yes
    if objective is not None:
        state.current_objective = objective
    if next_action is not None:
        state.next_action = next_action
    if interactive:
        state.current_objective = typer.prompt("Current objective", default=state.current_objective)
        state.next_action = typer.prompt("Immediate next action", default=state.next_action)
    append = not no_commits
    if interactive and append:
        append = typer.confirm("Append new commits to completed steps?", default=True)
    state, appended = refresh_git_facts(state, root, append_commits=append)
    save_state(root, state)
    console.print(
        f"[green]Updated[/green] {handoff_path(root)}\n"
        f"  {appended} commit(s) appended to completed steps · "
        f"{len(state.working_tree_changes)} working tree change(s) captured."
    )


@app.command()
def validate(path: Path = typer.Option(Path("."), help="Repository root.")) -> None:
    """Integrity-check .ai-context/ artifacts. Exit code 1 on any issue (hook/CI friendly)."""
    issues = validate_context(path.resolve())
    if issues:
        for issue in issues:
            console.print(f"[red]✗[/red] {issue}")
        raise typer.Exit(1)
    console.print("[green]✓[/green] .ai-context/ is valid: schema OK, all 7 handoff sections present.")
