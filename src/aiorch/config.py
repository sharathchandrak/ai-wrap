"""Configuration loading for ai-wrap.

Two layers (ADR-001 D2/D7-rev):

* Machine-global ``~/.ai-wrap/config.toml`` (override the directory with the
  ``AI_WRAP_HOME`` environment variable): Ollama endpoint, model profiles,
  default profile. Hardware-specific, never committed to any repo.
* Repo-level ``.ai-context/config.toml``: stack preset, compression budgets,
  optional profile override. Tracked, no secrets.

Resolution order for the active model profile: CLI flag > repo config >
global default.
"""

from __future__ import annotations

import os
import re
import tomllib
from pathlib import Path

from pydantic import BaseModel, Field

CONTEXT_DIR = ".ai-context"
GLOBAL_ENV_VAR = "AI_WRAP_HOME"


class OllamaConfig(BaseModel):
    base_url: str = "http://localhost:11434"
    connect_timeout_s: float = 3.0  # short: fail fast on wrong Tailscale IP / stopped server
    read_timeout_s: float = 60.0  # max silence BETWEEN streamed chunks, not total wall time


class ModelProfile(BaseModel):
    """Per-role model pinning for one hardware class."""

    router: str = "llama3.2:latest"  # triage / compression / handoff drafting
    coder: str = "qwen2.5-coder:1.5b"  # Tier 1 code generation
    heavy: str = "qwen2.5-coder:latest"  # opt-in only (@local); CPU-offloaded on 6 GB
    max_loaded_models: int = 1
    keep_alive: str = "30m"


def default_profiles() -> dict[str, ModelProfile]:
    return {
        "6gb": ModelProfile(coder="qwen2.5-coder:1.5b", max_loaded_models=1),
        "12gb": ModelProfile(coder="qwen2.5-coder:latest", max_loaded_models=2),
    }


class ProxyConfig(BaseModel):
    host: str = "127.0.0.1"  # never 0.0.0.0: local-only by design (ADR D5)
    port: int = 8787


class RoutingConfig(BaseModel):
    preset: str = "balanced"  # max_quality | balanced | quota_saver
    failover_threshold: float = 0.85  # proactive reroute at 85% of a rolling 60-min cap
    inject_handoff: bool = True
    local_fallback: bool = True  # terminal local-degraded hop after cloud providers
    triage: bool = True  # llama3.2 classification only when heuristics are ambiguous


class ProviderConfig(BaseModel):
    adapter: str  # "anthropic" | "gemini" | "ollama"
    base_url: str = ""  # optional override of the adapter default
    model: str = ""
    api_key_env: str = ""  # defaults: ANTHROPIC_API_KEY / GEMINI_API_KEY / none
    hourly_request_cap: int = 0  # 0 = unlimited
    hourly_token_cap: int = 0
    priority: int = 100  # lower = preferred in the Tier 2 failover chain


class DashboardConfig(BaseModel):
    cost_per_mtok: float = 3.0  # USD per million tokens, for the ROI savings heuristic


class GlobalConfig(BaseModel):
    default_profile: str = "6gb"
    ollama: OllamaConfig = Field(default_factory=OllamaConfig)
    profiles: dict[str, ModelProfile] = Field(default_factory=default_profiles)
    proxy: ProxyConfig = Field(default_factory=ProxyConfig)
    routing: RoutingConfig = Field(default_factory=RoutingConfig)
    providers: dict[str, ProviderConfig] = Field(default_factory=dict)  # empty = local-only
    dashboard: DashboardConfig = Field(default_factory=DashboardConfig)

    def profile(self, name: str | None = None) -> ModelProfile:
        key = name or self.default_profile
        if key not in self.profiles:
            known = ", ".join(sorted(self.profiles))
            raise ValueError(f"Unknown model profile '{key}'. Available: {known}")
        return self.profiles[key]


class CompressionConfig(BaseModel):
    budget_tokens: int = 1200  # max generated brief size
    num_ctx: int = 8192
    input_budget_tokens: int = 6000  # max filtered diff/log size sent to the model
    max_files: int = 40


class RepoConfig(BaseModel):
    stack: str = "mixed"
    profile: str | None = None  # per-repo override of the machine default
    compression: CompressionConfig = Field(default_factory=CompressionConfig)


DEFAULT_GLOBAL_TOML = """\
# ai-wrap machine-global configuration. No secrets belong here;
# Phase 3 API keys live in credentials.env next to this file.
default_profile = "6gb"

[ollama]
# Laptop-local Ollama. For the RTX 5070 desktop, use its Tailscale IP, e.g.:
# base_url = "http://100.x.y.z:11434"
base_url = "http://localhost:11434"
connect_timeout_s = 3
read_timeout_s = 60  # inter-chunk silence cap (streaming), NOT total wall time

[profiles.6gb]
router = "llama3.2:latest"
coder = "qwen2.5-coder:1.5b"
heavy = "qwen2.5-coder:latest"
max_loaded_models = 1
keep_alive = "30m"

[profiles.12gb]
router = "llama3.2:latest"
coder = "qwen2.5-coder:latest"
heavy = "qwen2.5-coder:latest"
max_loaded_models = 2
keep_alive = "30m"
"""


def global_home() -> Path:
    override = os.environ.get(GLOBAL_ENV_VAR)
    return Path(override) if override else Path.home() / ".ai-wrap"


def global_config_path() -> Path:
    return global_home() / "config.toml"


def load_global_config() -> GlobalConfig:
    path = global_config_path()
    if not path.exists():
        return GlobalConfig()
    with path.open("rb") as fh:
        return GlobalConfig.model_validate(tomllib.load(fh))


def write_global_config(*, overwrite: bool = False) -> tuple[Path, bool]:
    """Write the default global config. Returns (path, created)."""
    path = global_config_path()
    if path.exists() and not overwrite:
        return path, False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(DEFAULT_GLOBAL_TOML, encoding="utf-8")
    return path, True


VALID_PRESETS = ("max_quality", "balanced", "quota_saver")


def set_global_preset(preset: str) -> Path:
    """Persist the routing preset in ~/.ai-wrap/config.toml via a text patch.

    Preserves comments and all other settings (no full-file rewrite).
    """
    if preset not in VALID_PRESETS:
        raise ValueError(f"Unknown preset '{preset}'. Choose from {', '.join(VALID_PRESETS)}")
    path = global_config_path()
    if not path.exists():
        write_global_config()
    text = path.read_text(encoding="utf-8")
    if re.search(r"^preset\s*=", text, flags=re.MULTILINE):
        text = re.sub(r"^preset\s*=.*$", f'preset = "{preset}"', text, count=1, flags=re.MULTILINE)
    elif re.search(r"^\[routing\]\s*$", text, flags=re.MULTILINE):
        text = re.sub(r"^\[routing\]\s*$", f'[routing]\npreset = "{preset}"', text, count=1, flags=re.MULTILINE)
    else:
        text = text.rstrip() + f'\n\n[routing]\npreset = "{preset}"\n'
    path.write_text(text, encoding="utf-8")
    return path


def repo_config_path(repo_root: Path) -> Path:
    return repo_root / CONTEXT_DIR / "config.toml"


def load_repo_config(repo_root: Path) -> RepoConfig:
    path = repo_config_path(repo_root)
    if not path.exists():
        return RepoConfig()
    with path.open("rb") as fh:
        return RepoConfig.model_validate(tomllib.load(fh))
