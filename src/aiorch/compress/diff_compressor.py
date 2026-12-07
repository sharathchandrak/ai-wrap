"""Diff compression: git diff -> noise filter/budget -> Ollama -> validated brief.

Every attempt (success or failure) is recorded in local telemetry (G4).
"""

from __future__ import annotations

from pathlib import Path
from typing import cast

from aiorch.compress.diffsource import collect_diff, collect_stat
from aiorch.compress.filtering import FilteredDiff, estimate_tokens, filter_and_truncate, split_diff
from aiorch.compress.ollama_client import OllamaClient, OllamaError
from aiorch.compress.schemas import DiffSummary, enforce_budget
from aiorch.compress.service import (
    CompressionOutcome,
    CompressorInputError,
    active_profile,
    make_client,
)
from aiorch.state.store import StateError, load_state
from aiorch.telemetry.db import RunMetrics, record_run

SYSTEM_PROMPT = """You are a senior engineer compressing a git diff into a handoff digest.
Return ONLY JSON matching the schema. Be terse, concrete and factual; no markdown.
intent: one sentence describing what the change accomplishes.
files: only the most important changed files, one-line description each.
risks: concrete regression risks introduced (empty list if none).
test_notes: what to run to verify the change (deterministic commands if obvious)."""


def _user_prompt(filtered: FilteredDiff, stat: str) -> str:
    notes = "\n".join(f"- {n}" for n in filtered.notes) or "- none"
    stat_block = stat or "(no stat available)"
    return (
        "Compress this git diff into the required JSON handoff digest.\n\n"
        "COMPLETE FILE LIST (git diff --stat, every changed file with line counts):\n"
        f"{stat_block}\n\n"
        f"Filtering notes (patches below were filtered/truncated for budget):\n{notes}\n\n"
        f"DIFF PATCHES:\n{filtered.text}"
    )


def run_diff_compression(
    root: Path,
    *,
    staged: bool = False,
    ref: str | None = None,
    client: OllamaClient | None = None,
    model_override: str | None = None,
    profile_override: str | None = None,
) -> CompressionOutcome:
    profile, repo_cfg = active_profile(root, profile_override=profile_override)
    model = model_override or profile.router
    cfg = repo_cfg.compression

    raw = collect_diff(root, staged=staged, ref=ref)
    if not raw.strip():
        raise CompressorInputError("No diff to compress (clean working tree?). Use --staged or --ref A..B.")
    stat = collect_stat(root, staged=staged, ref=ref)
    try:
        working_set = {w.path for w in load_state(root).active_working_set}
    except StateError:
        working_set = set()
    budget = cfg.input_budget_tokens
    if budget >= 500:
        budget = min(budget, max(500, budget - estimate_tokens(stat)))
    filtered = filter_and_truncate(
        split_diff(raw), input_budget_tokens=budget, max_files=cfg.max_files, working_set=working_set
    )
    if not filtered.text.strip():
        raise CompressorInputError("Diff contains only excluded files (lockfiles / .ai-context / minified / binary).")

    owns_client = client is None
    client = client or make_client()
    try:
        try:
            client.ensure_model(model)
            summary, stats, attempts = client.chat_structured(
                model=model,
                system=SYSTEM_PROMPT,
                user=_user_prompt(filtered, stat),
                response_model=DiffSummary,
                num_ctx=cfg.num_ctx,
                keep_alive=profile.keep_alive,
            )
        except OllamaError as exc:
            record_run(
                root,
                RunMetrics(
                    kind="diff",
                    model=model,
                    status="error",
                    input_est_tokens=filtered.input_est_tokens,
                    error=str(exc)[:300],
                ),
            )
            raise
        summary = cast(DiffSummary, enforce_budget(summary, cfg.budget_tokens))
        record_run(
            root,
            RunMetrics(
                kind="diff",
                model=model,
                prompt_tokens=stats.prompt_tokens,
                eval_tokens=stats.eval_tokens,
                input_est_tokens=filtered.input_est_tokens,
                ttft_ms=stats.ttft_ms,
                total_ms=stats.total_ms,
            ),
        )
        return CompressionOutcome(
            summary=summary,
            stats=stats,
            model=model,
            input_est_tokens=filtered.input_est_tokens,
            attempts=attempts,
            notes=filtered.notes,
        )
    finally:
        if owns_client:
            client.close()
