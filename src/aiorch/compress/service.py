"""Shared plumbing for the compression services: client factory, outcome type, renderers, hybrid overlay.

Layering: this module sits ABOVE ``schemas`` and ``skeleton`` (it imports them, never the reverse), which keeps
``CompressionOutcome`` renderers out of the Pydantic schema module and avoids import cycles.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from aiorch.compress.backend import LocalRuntime, OllamaBackend, OpenAICompatBackend
from aiorch.compress.filtering import estimate_tokens
from aiorch.compress.ollama_client import OllamaError, RunStats
from aiorch.compress.schemas import (
    DiffSummary,
    LogSummary,
    enforce_budget_with_notes,
    render_diff_brief,
    render_log_brief,
)
from aiorch.config import (
    CompressionConfig,
    ConfigError,
    GlobalConfig,
    ModelProfile,
    RepoConfig,
    api_key_for,
    load_global_config,
    load_repo_config,
    resolve_embed_runtime,
    resolve_runtime_url,
)
from aiorch.state.store import context_dir
from aiorch.telemetry.db import RunMetrics, record_run

OFFLINE_NOTE_PREFIX = "local LLM unavailable:"
_SKELETON_SHARE = 0.55  # hybrid mode: ~55% skeleton / ~45% overlay of one shared cfg.budget_tokens envelope


class CompressorInputError(RuntimeError):
    """Bad/empty user input (clean tree, noise-only diff, empty log)."""


@dataclass
class CompressionOutcome:
    summary: DiffSummary | LogSummary | None = None  # verified LLM overlay only; None for deterministic runs
    stats: RunStats = field(default_factory=RunStats)
    model: str = "deterministic"
    input_est_tokens: int = 0
    attempts: int = 0
    notes: list[str] = field(default_factory=list)
    skeleton: str = ""
    compact_brief: str = ""
    mode: Literal["deterministic", "hybrid", "deterministic_fallback"] = "deterministic"
    fidelity_status: Literal["not_applicable", "passed", "failed"] = "not_applicable"
    fidelity_warnings: list[str] = field(default_factory=list)
    fidelity_rule_codes: list[str] = field(default_factory=list)
    raw_est_tokens: int = 0
    emitted_est_tokens: int = 0
    net_tokens_saved: int = 0
    capture_path: str | None = None
    budget_omissions: list[str] = field(default_factory=list)


def make_runtime(
    cfg: GlobalConfig | None = None,
    *,
    connect_timeout: float | None = None,
    read_timeout: float | None = None,
) -> LocalRuntime | None:
    """Build the configured local chat/compression runtime, or None when backend == 'none'."""
    active_cfg = cfg or load_global_config()
    url = resolve_runtime_url(active_cfg)
    if active_cfg.local_runtime.backend == "none" or not url:
        return None
    ct = active_cfg.ollama.connect_timeout_s if connect_timeout is None else connect_timeout
    rt = active_cfg.ollama.read_timeout_s if read_timeout is None else read_timeout
    if active_cfg.local_runtime.backend == "openai_compat":
        return OpenAICompatBackend(
            url,
            api_key=api_key_for(active_cfg.local_runtime.api_key_env),
            connect_timeout=ct,
            read_timeout=rt,
        )
    return OllamaBackend(url, connect_timeout=ct, read_timeout=rt)


def make_embed_runtime(
    cfg: GlobalConfig | None = None,
    *,
    connect_timeout: float | None = None,
    read_timeout: float | None = None,
) -> tuple[str, LocalRuntime] | None:
    """Build `(effective_backend, runtime)` for semantic cache embeddings, or None if disabled."""
    active_cfg = cfg or load_global_config()
    spec = resolve_embed_runtime(active_cfg)
    if spec is None:
        return None
    eff_backend, url, key_env = spec
    ct = active_cfg.ollama.connect_timeout_s if connect_timeout is None else connect_timeout
    rt = active_cfg.ollama.read_timeout_s if read_timeout is None else read_timeout
    if eff_backend == "openai_compat":
        return eff_backend, OpenAICompatBackend(
            url,
            api_key=api_key_for(key_env),
            connect_timeout=ct,
            read_timeout=rt,
        )
    return eff_backend, OllamaBackend(url, connect_timeout=ct, read_timeout=rt)


def make_client() -> LocalRuntime | None:
    """Compatibility factory delegating to `make_runtime()` for tests and callers."""
    return make_runtime()


def resolve_active_profile(
    root: Path,
    *,
    global_cfg: GlobalConfig | None = None,
    profile_override: str | None = None,
) -> tuple[str, ModelProfile, Literal["repo", "global"]]:
    """Fail-open profile resolution: override > repo config > global default."""
    cfg = global_cfg or load_global_config()
    if profile_override:
        try:
            return profile_override, cfg.profile(profile_override), "global"
        except ConfigError:
            return cfg.default_profile, cfg.profile(), "global"
    try:
        repo_cfg = load_repo_config(root)
        if repo_cfg.profile:
            return repo_cfg.profile, cfg.profile(repo_cfg.profile), "repo"
    except ConfigError:
        pass
    return cfg.default_profile, cfg.profile(), "global"


def active_profile(root: Path, *, profile_override: str | None = None) -> tuple[ModelProfile, RepoConfig]:
    """Profile resolution: CLI flag > repo config override > machine-global default."""
    global_cfg = load_global_config()
    repo_cfg = load_repo_config(root)
    return global_cfg.profile(profile_override or repo_cfg.profile), repo_cfg


# --------------------------------------------------------------------------- renderers


def _render_overlay(summary: DiffSummary | LogSummary) -> str:
    if isinstance(summary, DiffSummary):
        return render_diff_brief(summary)
    return render_log_brief(summary)


def render_compression_output(outcome: CompressionOutcome) -> str:
    """Full CLI/MCP output: skeleton + verified overlay + omission/fidelity/extra notes (ASCII punctuation)."""
    parts: list[str] = []
    if outcome.skeleton:
        parts.append(outcome.skeleton)
    if outcome.summary is not None:
        parts.append("Local LLM overlay (fidelity-verified):\n" + _render_overlay(outcome.summary))
    extras = [
        *outcome.budget_omissions,
        *(f"overlay discarded ({w})" for w in outcome.fidelity_warnings),
        *(n for n in outcome.notes if n not in outcome.skeleton),
    ]
    if extras:
        parts.append("Notes:\n" + "\n".join(f"- {e}" for e in extras))
    return "\n\n".join(parts)


def render_handoff_brief(outcome: CompressionOutcome, *, max_chars: int = 2400) -> str:
    """Compact brief for HANDOFF/SESSION_STATE (kept well under the 3,200-char startup-hook cap)."""
    if isinstance(outcome.summary, DiffSummary):
        return render_diff_brief(outcome.summary, notes=outcome.notes)[:max_chars]
    return (outcome.compact_brief or outcome.skeleton)[:max_chars]


# --------------------------------------------------------------------------- hybrid overlay


@dataclass
class HybridRequest:
    kind: Literal["diff", "log", "tier0"]
    cfg: CompressionConfig
    model: str
    keep_alive: str
    raw_est_tokens: int
    input_est_tokens: int
    system_prompt: str
    user_prompt: str
    response_model: type[DiffSummary] | type[LogSummary]
    skeleton_builder: Callable[[int], str | tuple[str, list[str]]]
    # (summary, raw_est_tokens, pre_trim_overlay_tokens) -> (warnings, rule_codes)
    check_fidelity: Callable[[DiffSummary | LogSummary, int, int], tuple[list[str], list[str]]]
    notes: list[str] = field(default_factory=list)
    compact_brief: str = ""
    capture_path: str | None = None
    error_signatures: set[str] | None = None
    deterministic: bool = False


def _build_skeleton(req: HybridRequest, budget: int) -> tuple[str, list[str]]:
    """Normalize builders that return either ``str`` or ``(str, skeleton_notes)``."""
    built = req.skeleton_builder(budget)
    if isinstance(built, tuple):
        return built[0], list(built[1])
    return built, []


def _set_skeleton(outcome: CompressionOutcome, req: HybridRequest, budget: int) -> None:
    """(Re)build the skeleton and merge its notes without dropping later notes (e.g. offline notice)."""
    skeleton, skel_notes = _build_skeleton(req, budget)
    outcome.skeleton = skeleton
    outcome.notes = [
        *req.notes,
        *(n for n in outcome.notes if n not in req.notes and n.startswith(OFFLINE_NOTE_PREFIX)),
    ]
    for note in skel_notes:
        if note not in outcome.notes:
            outcome.notes.append(note)


def _apply_overlay(outcome: CompressionOutcome, req: HybridRequest, summary: DiffSummary | LogSummary) -> None:
    """Fidelity-check BEFORE trimming; fail closed to the full-budget skeleton, else share one budget envelope."""
    overlay_tokens = estimate_tokens(_render_overlay(summary))
    warnings, codes = req.check_fidelity(summary, req.raw_est_tokens, overlay_tokens)
    if codes:
        outcome.mode = "deterministic_fallback"
        outcome.fidelity_status = "failed"
        outcome.fidelity_warnings = warnings
        outcome.fidelity_rule_codes = codes
        return
    budget = req.cfg.budget_tokens
    skeleton_budget = int(budget * _SKELETON_SHARE)
    trimmed, omissions = enforce_budget_with_notes(
        summary, budget - skeleton_budget, error_signatures=req.error_signatures
    )
    outcome.summary = trimmed
    _set_skeleton(outcome, req, skeleton_budget)
    outcome.mode = "hybrid"
    outcome.fidelity_status = "passed"
    outcome.budget_omissions = omissions


def _try_overlay(
    outcome: CompressionOutcome,
    req: HybridRequest,
    client: LocalRuntime | None,
    client_factory: Callable[[], LocalRuntime | None],
) -> str:
    """Call the local model once. Returns the (truncated) error text on OllamaError, else ''."""
    owns_client = client is None
    active: LocalRuntime | None = client
    try:
        active = active if active is not None else client_factory()
        if active is None:
            outcome.model = "deterministic"
            outcome.notes.append("deterministic mode: local LLM backend is disabled ('none')")
            return ""
        ensure_fn = getattr(active, "ensure_model", None)
        effective_model = (ensure_fn(req.model) if callable(ensure_fn) else req.model) or req.model
        summary, stats, attempts = active.chat_structured(
            model=effective_model,
            system=req.system_prompt,
            user=req.user_prompt,
            response_model=req.response_model,
            num_ctx=req.cfg.num_ctx,
            keep_alive=req.keep_alive,
        )
    except OllamaError as exc:
        outcome.notes.append(f"{OFFLINE_NOTE_PREFIX} {exc}; returned deterministic skeleton")
        return str(exc)[:300]
    finally:
        if owns_client and active is not None:
            active.close()
    outcome.model = effective_model
    outcome.stats = stats
    outcome.attempts = attempts
    _apply_overlay(outcome, req, summary)
    return ""


def _record(root: Path, outcome: CompressionOutcome, req: HybridRequest, error: str) -> None:
    if not context_dir(root).is_dir():
        return  # uninitialized repos never get .ai-context/ telemetry
    record_run(
        root,
        RunMetrics(
            kind=req.kind,
            model=outcome.model,
            status="ok",
            prompt_tokens=outcome.stats.prompt_tokens,
            eval_tokens=outcome.stats.eval_tokens,
            input_est_tokens=req.input_est_tokens,
            ttft_ms=outcome.stats.ttft_ms,
            total_ms=outcome.stats.total_ms,
            error=error,
            mode=outcome.mode,
            fidelity_status=outcome.fidelity_status,
            raw_est_tokens=outcome.raw_est_tokens,
            emitted_est_tokens=outcome.emitted_est_tokens,
            net_tokens_saved=outcome.net_tokens_saved,
            fidelity_warning=",".join(outcome.fidelity_rule_codes)[:120],
        ),
    )


def run_hybrid_overlay(
    root: Path,
    req: HybridRequest,
    *,
    client: LocalRuntime | None = None,
    client_factory: Callable[[], LocalRuntime | None] = make_runtime,
) -> CompressionOutcome:
    """Deterministic skeleton first; optional verified local-LLM overlay second (never raises OllamaError)."""
    outcome = CompressionOutcome(
        input_est_tokens=req.input_est_tokens,
        notes=list(req.notes),
        compact_brief=req.compact_brief,
        raw_est_tokens=req.raw_est_tokens,
        capture_path=req.capture_path,
    )
    _set_skeleton(outcome, req, req.cfg.budget_tokens)
    error = ""
    if not req.deterministic and req.raw_est_tokens >= req.cfg.min_llm_tokens:
        error = _try_overlay(outcome, req, client, client_factory)
    outcome.emitted_est_tokens = estimate_tokens(render_compression_output(outcome))
    outcome.net_tokens_saved = max(0, outcome.raw_est_tokens - outcome.emitted_est_tokens)
    _record(root, outcome, req, error)
    return outcome
