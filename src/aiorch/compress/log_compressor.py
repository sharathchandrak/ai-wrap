"""Log compression: build/test log -> head+tail truncation -> Ollama -> causes/fixes."""

from __future__ import annotations

from pathlib import Path
from typing import cast

from aiorch.compress.filtering import estimate_tokens
from aiorch.compress.ollama_client import OllamaClient, OllamaError
from aiorch.compress.schemas import LogSummary, enforce_budget
from aiorch.compress.service import (
    CompressionOutcome,
    CompressorInputError,
    active_profile,
    make_client,
)
from aiorch.telemetry.db import RunMetrics, record_run

SYSTEM_PROMPT = """You are a senior engineer analyzing a build/test log or stack trace.
Return ONLY JSON matching the schema. Be terse and evidence-based; no markdown.
severity: info | warning | error | critical.
root_causes: up to 4 likely causes with the log evidence supporting each.
fix_options: concrete next debugging/fix steps, most likely first."""


def truncate_log(text: str, budget_tokens: int) -> tuple[str, list[str]]:
    """Deterministic head(20%)+tail(80%) truncation — stack traces live at the end."""
    if estimate_tokens(text) <= budget_tokens:
        return text, []
    char_budget = budget_tokens * 4
    head_chars = char_budget // 5
    tail_chars = char_budget - head_chars
    omitted = len(text) - head_chars - tail_chars
    truncated = text[:head_chars] + f"\n... ({omitted} chars omitted by ai-wrap) ...\n" + text[-tail_chars:]
    return truncated, [f"log truncated: {omitted} middle chars omitted to fit input budget"]


def run_log_compression(
    root: Path,
    log_text: str,
    *,
    client: OllamaClient | None = None,
    model_override: str | None = None,
    profile_override: str | None = None,
) -> CompressionOutcome:
    if not log_text.strip():
        raise CompressorInputError("Empty log input. Provide a file path or pipe a log via stdin.")
    profile, repo_cfg = active_profile(root, profile_override=profile_override)
    model = model_override or profile.router
    cfg = repo_cfg.compression
    text, notes = truncate_log(log_text, cfg.input_budget_tokens)

    owns_client = client is None
    client = client or make_client()
    try:
        try:
            client.ensure_model(model)
            summary, stats, attempts = client.chat_structured(
                model=model,
                system=SYSTEM_PROMPT,
                user=f"Analyze this log and return the required JSON:\n\n{text}",
                response_model=LogSummary,
                num_ctx=cfg.num_ctx,
                keep_alive=profile.keep_alive,
            )
        except OllamaError as exc:
            record_run(
                root,
                RunMetrics(
                    kind="log",
                    model=model,
                    status="error",
                    input_est_tokens=estimate_tokens(text),
                    error=str(exc)[:300],
                ),
            )
            raise
        summary = cast(LogSummary, enforce_budget(summary, cfg.budget_tokens))
        record_run(
            root,
            RunMetrics(
                kind="log",
                model=model,
                prompt_tokens=stats.prompt_tokens,
                eval_tokens=stats.eval_tokens,
                input_est_tokens=estimate_tokens(text),
                ttft_ms=stats.ttft_ms,
                total_ms=stats.total_ms,
            ),
        )
        return CompressionOutcome(
            summary=summary,
            stats=stats,
            model=model,
            input_est_tokens=estimate_tokens(text),
            attempts=attempts,
            notes=notes,
        )
    finally:
        if owns_client:
            client.close()
