"""Shared plumbing for the compression services (client factory, outcome type)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from aiorch.compress.ollama_client import OllamaClient, RunStats
from aiorch.compress.schemas import DiffSummary, LogSummary
from aiorch.config import ModelProfile, RepoConfig, load_global_config, load_repo_config


class CompressorInputError(RuntimeError):
    """Bad/empty user input (clean tree, noise-only diff, empty log)."""


@dataclass
class CompressionOutcome:
    summary: DiffSummary | LogSummary
    stats: RunStats
    model: str
    input_est_tokens: int
    attempts: int = 1
    notes: list[str] = field(default_factory=list)


def make_client() -> OllamaClient:
    cfg = load_global_config().ollama
    return OllamaClient(
        cfg.base_url,
        connect_timeout=cfg.connect_timeout_s,
        read_timeout=cfg.read_timeout_s,
    )


def active_profile(root: Path, *, profile_override: str | None = None) -> tuple[ModelProfile, RepoConfig]:
    """Profile resolution: CLI flag > repo config override > machine-global default."""
    global_cfg = load_global_config()
    repo_cfg = load_repo_config(root)
    return global_cfg.profile(profile_override or repo_cfg.profile), repo_cfg
