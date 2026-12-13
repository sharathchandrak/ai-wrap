"""Log compression: build/test log -> scrub -> deterministic failure skeleton -> optional verified LLM overlay.

The skeleton (deduplicated error/traceback clusters with line ranges that point into the scrubbed capture file) is
always produced. A local Ollama model adds a root-cause overlay only for sufficiently large inputs and only when it
passes the fidelity gate; offline/failed overlays fall back to the skeleton instead of raising.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from aiorch.compress.captures import bound_capture_text, write_capture
from aiorch.compress.fidelity import check_log_fidelity, extract_error_signatures
from aiorch.compress.filtering import (
    estimate_tokens,
    normalize_newlines,
    scrub_secrets,
    strip_ansi,
    truncate_log,
)
from aiorch.compress.ollama_client import OllamaClient
from aiorch.compress.schemas import LogSummary
from aiorch.compress.service import (
    CompressionOutcome,
    CompressorInputError,
    HybridRequest,
    active_profile,
    make_client,
    run_hybrid_overlay,
)
from aiorch.compress.skeleton import build_log_skeleton, extract_log_prompt_context

SYSTEM_PROMPT = """You are a senior engineer analyzing a build/test log or stack trace.
Return ONLY JSON matching the schema. Be terse and evidence-based; no markdown.
severity: info | warning | error | critical. If the user message states a non-zero `Exit code`, severity MUST NOT
be info.
root_causes: up to 4 likely causes. Each `evidence` MUST quote verbatim error codes, exception/error class names and
failing test names from the log (never paraphrase them).
fix_options: concrete next debugging/fix steps, most likely first."""

__all__ = ["run_log_compression", "truncate_log"]  # truncate_log stays re-exported for existing callers

_TINY_LOG_MAX_TOKENS = 250
_TINY_LOG_MAX_LINES = 40


def _user_prompt(body: str, exit_code: int | None) -> str:
    header = f"Exit code: {exit_code}\n\n" if exit_code is not None else ""
    return f"Analyze this log and return the required JSON:\n\n{header}{body}"


def run_log_compression(
    root: Path,
    log_text: str,
    *,
    client: OllamaClient | None = None,
    model_override: str | None = None,
    profile_override: str | None = None,
    deterministic: bool = False,
    exit_code: int | None = None,
    prewritten_capture_path: str | None = None,
    telemetry_kind: Literal["log", "tier0"] = "log",
) -> CompressionOutcome:
    clean_text = normalize_newlines(scrub_secrets(strip_ansi(log_text)))
    if not clean_text.strip():
        raise CompressorInputError("Empty log input. Provide a file path or pipe a log via stdin.")
    profile, repo_cfg = active_profile(root, profile_override=profile_override)
    cfg = repo_cfg.compression

    raw_est_tokens = estimate_tokens(clean_text)
    if prewritten_capture_path is not None:
        capture_path: str | None = prewritten_capture_path
        cap_slice = bound_capture_text(clean_text)
    elif raw_est_tokens <= _TINY_LOG_MAX_TOKENS and len(clean_text.splitlines()) <= _TINY_LOG_MAX_LINES:
        capture_path, cap_slice = None, bound_capture_text(clean_text)
    else:
        capture_path, cap_slice = write_capture(root, kind="log", scrubbed_text=clean_text)

    signatures = extract_error_signatures(clean_text)
    prompt_body, prompt_notes = extract_log_prompt_context(clean_text, input_budget_tokens=cfg.input_budget_tokens)

    def skeleton_builder(budget: int) -> tuple[str, list[str]]:
        return build_log_skeleton(clean_text, budget_tokens=budget, capture_path=capture_path, capture_slice=cap_slice)

    def check_fidelity(summary, raw_tokens: int, overlay_tokens: int) -> tuple[list[str], list[str]]:
        return check_log_fidelity(
            summary,
            error_signatures=signatures,
            exit_code=exit_code,
            raw_est_tokens=raw_tokens,
            pre_trim_overlay_tokens=overlay_tokens,
        )

    return run_hybrid_overlay(
        root,
        HybridRequest(
            kind=telemetry_kind,
            cfg=cfg,
            model=model_override or profile.router,
            keep_alive=profile.keep_alive,
            raw_est_tokens=raw_est_tokens,
            input_est_tokens=estimate_tokens(prompt_body),
            system_prompt=SYSTEM_PROMPT,
            user_prompt=_user_prompt(prompt_body, exit_code),
            response_model=LogSummary,
            skeleton_builder=skeleton_builder,
            check_fidelity=check_fidelity,
            notes=list(prompt_notes),
            capture_path=capture_path,
            error_signatures=signatures or None,
            deterministic=deterministic,
        ),
        client=client,
        client_factory=make_client,
    )
