"""Diff compression: git diff -> noise/secret filter -> deterministic skeleton -> optional verified LLM overlay.

The deterministic skeleton is always produced. A local Ollama model adds an overlay only when the input is large
enough and the overlay passes the fidelity gate; offline/failed overlays fall back to the skeleton (never an error).
Every run is recorded in local telemetry (G4) when the repository is initialized.
"""

from __future__ import annotations

from pathlib import Path

from aiorch.compress.captures import write_capture
from aiorch.compress.diffsource import collect_diff
from aiorch.compress.fidelity import check_diff_fidelity, extract_rename_sources
from aiorch.compress.filtering import (
    FilteredDiff,
    estimate_tokens,
    filter_and_truncate,
    split_diff,
)
from aiorch.compress.ollama_client import OllamaClient
from aiorch.compress.schemas import DiffSummary
from aiorch.compress.service import (
    CompressionOutcome,
    CompressorInputError,
    HybridRequest,
    active_profile,
    make_client,
    run_hybrid_overlay,
)
from aiorch.compress.skeleton import build_compact_diff_brief, build_diff_skeleton, diff_file_summary
from aiorch.config import CompressionConfig
from aiorch.state.store import StateError, load_state

SYSTEM_PROMPT = """You are a senior engineer compressing a git diff into a handoff digest.
Return ONLY JSON matching the schema. Be terse, concrete and factual; no markdown.
intent: one sentence describing what the change accomplishes.
files: only the most important changed files; `path` must be copied VERBATIM (relative path) from the file list;
one-line description each.
risks: concrete regression risks introduced (empty list if none).
test_notes: what to run to verify the change (deterministic commands if obvious)."""


def _user_prompt(filtered: FilteredDiff, file_summary: str) -> str:
    notes = "\n".join(f"- {n}" for n in filtered.notes) or "- none"
    return (
        "Compress this git diff into the required JSON handoff digest.\n\n"
        "COMPLETE FILE LIST (every changed file after secret/noise exclusion; copy paths verbatim):\n"
        f"{file_summary or '(none)'}\n\n"
        f"Filtering notes (patches below were filtered/truncated for budget):\n{notes}\n\n"
        f"DIFF PATCHES:\n{filtered.text}"
    )


def _filter_with_summary_reserve(raw: str, cfg: CompressionConfig, working_set: set[str]) -> tuple[FilteredDiff, str]:
    """Two-step pass: size the file summary first, then give the patches the remaining input budget."""
    files = split_diff(raw)
    budget = cfg.input_budget_tokens
    probe = filter_and_truncate(files, input_budget_tokens=budget, max_files=cfg.max_files, working_set=working_set)
    reserve = estimate_tokens(diff_file_summary(probe.kept_files, set(probe.kept_paths)))
    if budget >= 500:
        budget = min(budget, max(500, budget - reserve))
    filtered = filter_and_truncate(files, input_budget_tokens=budget, max_files=cfg.max_files, working_set=working_set)
    return filtered, diff_file_summary(filtered.kept_files, set(filtered.kept_paths))


def _load_working_set(root: Path) -> set[str]:
    try:
        return {w.path for w in load_state(root).active_working_set}
    except StateError:
        return set()


def run_diff_compression(
    root: Path,
    *,
    staged: bool = False,
    ref: str | None = None,
    client: OllamaClient | None = None,
    model_override: str | None = None,
    profile_override: str | None = None,
    deterministic: bool = False,
    write_capture_file: bool = True,
) -> CompressionOutcome:
    profile, repo_cfg = active_profile(root, profile_override=profile_override)
    cfg = repo_cfg.compression

    raw = collect_diff(root, staged=staged, ref=ref)
    if not raw.strip():
        raise CompressorInputError("No diff to compress (clean working tree?). Use --staged or --ref A..B.")
    filtered, file_summary = _filter_with_summary_reserve(raw, cfg, _load_working_set(root))
    if not filtered.kept_files:
        raise CompressorInputError("Diff contains only excluded files (lockfiles / .ai-context / minified / binary).")

    capture_path: str | None = None
    if write_capture_file:
        capture_path, _ = write_capture(
            root, kind="diff", scrubbed_text="\n".join(f.patch for f in filtered.kept_files)
        )

    kept = filtered.kept_files
    valid_paths = [f.path for f in kept] + sorted(extract_rename_sources(kept))

    def skeleton_builder(budget: int) -> str:
        return build_diff_skeleton(kept, notes=filtered.notes, capture_path=capture_path, budget_tokens=budget)

    def check_fidelity(summary, raw_tokens: int, overlay_tokens: int) -> tuple[list[str], list[str]]:
        return check_diff_fidelity(
            summary, valid_paths, raw_est_tokens=raw_tokens, pre_trim_overlay_tokens=overlay_tokens
        )

    return run_hybrid_overlay(
        root,
        HybridRequest(
            kind="diff",
            cfg=cfg,
            model=model_override or profile.router,
            keep_alive=profile.keep_alive,
            raw_est_tokens=filtered.raw_est_tokens,
            input_est_tokens=filtered.input_est_tokens,
            system_prompt=SYSTEM_PROMPT,
            user_prompt=_user_prompt(filtered, file_summary),
            response_model=DiffSummary,
            skeleton_builder=skeleton_builder,
            check_fidelity=check_fidelity,
            notes=list(filtered.notes),
            compact_brief=build_compact_diff_brief(kept, notes=filtered.notes, max_chars=2400),
            capture_path=capture_path,
            deterministic=deterministic,
        ),
        client=client,
        client_factory=make_client,
    )
