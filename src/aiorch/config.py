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

import math
import os
import re
import tempfile
import threading
import time
import tomllib
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse, urlunparse

from pydantic import BaseModel, Field, ValidationError, model_validator

CONTEXT_DIR = ".ai-context"
GLOBAL_ENV_VAR = "AI_WRAP_HOME"

_PROFILE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")
_MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/@-]{0,127}$")
_ENV_VAR_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_GLOBAL_CFG_THREAD_LOCK = threading.Lock()
_DEFAULT_OLLAMA_URL = "http://localhost:11434"
_DEFAULT_OPENAI_COMPAT_URL = "http://127.0.0.1:8080"
_WILDCARD_HOSTS = {"", "0.0.0.0", "::"}


class ConfigError(ValueError):
    """Raised when configuration loading, validation, or patching fails."""


def _replace_with_retry(src: str, dst: Path) -> None:
    if os.name != "nt":
        os.replace(src, dst)
        return
    for attempt in range(5):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.02 * (2**attempt))


def atomic_write_text(path: Path, text: str) -> None:
    """Write UTF-8 LF text atomically, closing the temp file before os.replace (Windows-safe)."""
    if path.exists():
        try:
            if path.read_text(encoding="utf-8") == text:
                return
        except (OSError, UnicodeDecodeError):
            pass
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            fh.write(text)
            tmp_name = fh.name
        _replace_with_retry(tmp_name, path)
    except BaseException:
        if tmp_name is not None:
            try:
                Path(tmp_name).unlink(missing_ok=True)
            except OSError:
                pass
        raise


@contextmanager
def file_lock(lock_path: Path, *, timeout_s: float = 10.0) -> Iterator[None]:
    """Cross-process exclusive file lock using non-blocking msvcrt retries on Windows and fcntl on POSIX."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+b") as fh:
        fd = fh.fileno()
        if os.name == "nt":
            import msvcrt

            deadline = time.monotonic() + timeout_s
            delay = 0.005
            while True:
                try:
                    fh.seek(0)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    break
                except OSError as exc:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Timed out acquiring file lock: {lock_path}") from exc
                    time.sleep(delay)
                    delay = min(0.02, delay * 2)
            try:
                yield
            finally:
                fh.seek(0)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)


@contextmanager
def _global_config_lock() -> Iterator[None]:
    with _GLOBAL_CFG_THREAD_LOCK, file_lock(global_home() / ".config.lock"):
        yield


def is_local_adapter(adapter: str) -> bool:
    """Return True when a configured provider adapter targets a zero-cost local runtime."""
    return adapter in {"ollama", "openai_compat"}


def local_provider_names(cfg: GlobalConfig) -> set[str]:
    """Return all provider names treated as local (always includes 'local')."""
    return {"local"} | {name for name, p in cfg.providers.items() if is_local_adapter(p.adapter)}


def _has_control_or_space(raw: str) -> bool:
    return not raw or any(ord(c) < 0x20 or c == "\x7f" or c.isspace() for c in raw)


def _prepare_ollama_candidate(raw: str) -> tuple[str, bool] | None:
    if _has_control_or_space(raw):
        return None
    if "://" in raw:
        return (raw, True) if raw.startswith(("http://", "https://")) else None
    if raw == "::":
        return "http://[::]", False
    if raw.startswith("::") and not raw.startswith("["):
        return f"http://[{raw}]", False
    return f"http://{raw}", False


def _normalize_host_and_port(candidate: str, *, default_port: int | None) -> str | None:
    if _has_control_or_space(candidate):
        return None
    try:
        parsed = urlparse(candidate)
        port = parsed.port
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
        return None
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        return None
    if parsed.query or parsed.fragment:
        return None
    hostname = parsed.hostname.lower()
    mapped = "localhost" if hostname in _WILDCARD_HOSTS else hostname
    host_part = f"[{mapped}]" if ":" in mapped else mapped
    resolved_port = default_port if port is None else port
    netloc = f"{host_part}:{resolved_port}" if resolved_port is not None else host_part
    return urlunparse((parsed.scheme, netloc, parsed.path.rstrip("/"), "", "", ""))


def resolve_ollama_url(cfg: GlobalConfig | None = None, env: Mapping[str, str] | None = None) -> str:
    """Resolve the active Ollama endpoint URL with probe.py precedence and wildcard normalization."""
    cfg_url = (cfg.ollama.base_url if cfg is not None else _DEFAULT_OLLAMA_URL).strip()
    env_map = env if env is not None else os.environ
    env_host = str(env_map.get("OLLAMA_HOST", "")).strip()
    raw = env_host if (env_host and (cfg is None or cfg_url.rstrip("/") == _DEFAULT_OLLAMA_URL)) else cfg_url
    prepared = _prepare_ollama_candidate(raw)
    if prepared is None:
        return _DEFAULT_OLLAMA_URL
    candidate, had_scheme = prepared
    normalized = _normalize_host_and_port(candidate, default_port=None if had_scheme else 11434)
    return normalized or _DEFAULT_OLLAMA_URL


def _validate_base_url(url: str, *, label: str = "runtime base_url") -> str:
    clean = url.strip()
    normalized = _normalize_host_and_port(clean, default_port=None)
    if normalized is None:
        raise ConfigError(f"Invalid {label}: {url!r}")
    return normalized


def normalize_openai_v1_url(url: str) -> str:
    """Validate an OpenAI-compatible runtime URL and ensure it ends cleanly with `/v1`."""
    clean = _validate_base_url(url, label="OpenAI-compatible base_url")
    path = urlparse(clean).path.rstrip("/")
    return clean if (path == "/v1" or path.endswith("/v1")) else f"{clean}/v1"


class OllamaConfig(BaseModel):
    base_url: str = "http://localhost:11434"
    connect_timeout_s: float = 3.0  # short: fail fast on wrong Tailscale IP / stopped server
    read_timeout_s: float = 60.0  # max silence BETWEEN streamed chunks, not total wall time


class LocalRuntimeConfig(BaseModel):
    """Local LLM runtime selector (`ollama`, `openai_compat`, or `none`) plus optional split embed server."""

    backend: Literal["ollama", "openai_compat", "none"] = "ollama"
    base_url: str = ""
    api_key_env: str = ""
    embed_backend: Literal["same", "ollama", "openai_compat", "disabled"] = "same"
    embed_base_url: str = ""

    @model_validator(mode="after")
    def _validate_runtime_fields(self) -> LocalRuntimeConfig:
        if self.base_url.strip():
            self.base_url = _validate_base_url(self.base_url, label="local_runtime.base_url")
        else:
            self.base_url = ""
        if self.embed_base_url.strip():
            self.embed_base_url = _validate_base_url(self.embed_base_url, label="local_runtime.embed_base_url")
        else:
            self.embed_base_url = ""
        clean_env = self.api_key_env.strip()
        if clean_env and not _ENV_VAR_NAME_RE.match(clean_env):
            raise ValueError(f"Invalid env var name for local_runtime.api_key_env: {self.api_key_env!r}")
        self.api_key_env = clean_env
        return self


class ModelProfile(BaseModel):
    """Per-role model pinning for one hardware class."""

    router: str = "llama3.2:latest"  # triage / compression / handoff drafting
    coder: str = "qwen2.5-coder:1.5b"  # Tier 1 code generation
    heavy: str = "qwen2.5-coder:latest"  # opt-in only (@local); CPU-offloaded on 6 GB
    embed_model: str = "nomic-embed-text"  # local semantic Q&A cache embeddings
    embed_num_gpu: int | None = None  # 0 forces CPU RAM so 6 GB VRAM coder stays resident
    max_loaded_models: int = 1
    keep_alive: str = "30m"


def default_profiles() -> dict[str, ModelProfile]:
    return {
        "cpu": ModelProfile(
            router="qwen2.5-coder:1.5b",
            coder="qwen2.5-coder:1.5b",
            heavy="qwen2.5-coder:3b",
            embed_num_gpu=0,
            max_loaded_models=1,
            keep_alive="10m",
        ),
        "6gb": ModelProfile(coder="qwen2.5-coder:1.5b", embed_num_gpu=0, max_loaded_models=1),
        "12gb": ModelProfile(coder="qwen2.5-coder:latest", embed_num_gpu=None, max_loaded_models=2),
        "24gb": ModelProfile(
            router="llama3.2:latest",
            coder="qwen2.5-coder:14b",
            heavy="qwen2.5-coder:14b",
            embed_num_gpu=None,
            max_loaded_models=3,
        ),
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
    adapter: str  # "anthropic" | "gemini" | "ollama" | "openai_compat"
    base_url: str = ""  # optional override of the adapter default
    model: str = ""
    api_key_env: str = ""  # defaults: ANTHROPIC_API_KEY / GEMINI_API_KEY / none
    hourly_request_cap: int = 0  # 0 = unlimited
    hourly_token_cap: int = 0
    priority: int = 100  # lower = preferred in the Tier 2 failover chain
    subscription: str = ""  # optional named pool in [subscriptions.<name>]
    input_cost_per_mtok: float = 0.0  # optional override of built-in model pricing
    output_cost_per_mtok: float = 0.0


class SubscriptionConfig(BaseModel):
    """Optional multi-window quota / spend pool (1h, 5h, daily, weekly, monthly)."""

    providers: list[str] = Field(default_factory=list)
    window_1h_tokens: int = 0
    window_1h_requests: int = 0
    window_5h_tokens: int = 0
    window_5h_requests: int = 0
    daily_tokens: int = 0
    daily_usd: float = 0.0
    weekly_tokens: int = 0
    monthly_budget_usd: float = 0.0
    reset_day: int = Field(default=1, ge=1, le=28)


class DashboardConfig(BaseModel):
    cost_per_mtok: float = 3.0  # USD per million tokens, for the ROI savings heuristic


class SetupConfig(BaseModel):
    shell_guard: bool = False


class GlobalConfig(BaseModel):
    default_profile: str = "6gb"
    ollama: OllamaConfig = Field(default_factory=OllamaConfig)
    local_runtime: LocalRuntimeConfig = Field(default_factory=LocalRuntimeConfig)
    profiles: dict[str, ModelProfile] = Field(default_factory=default_profiles)
    proxy: ProxyConfig = Field(default_factory=ProxyConfig)
    routing: RoutingConfig = Field(default_factory=RoutingConfig)
    providers: dict[str, ProviderConfig] = Field(default_factory=dict)  # empty = local-only
    subscriptions: dict[str, SubscriptionConfig] = Field(default_factory=dict)
    dashboard: DashboardConfig = Field(default_factory=DashboardConfig)
    setup: SetupConfig = Field(default_factory=SetupConfig)

    def profile(self, name: str | None = None) -> ModelProfile:
        key = name or self.default_profile
        if key not in self.profiles:
            known = ", ".join(sorted(self.profiles))
            raise ConfigError(f"Unknown model profile '{key}'. Available: {known}")
        return self.profiles[key]


class CompressionConfig(BaseModel):
    budget_tokens: int = 1200  # max generated brief size
    num_ctx: int = 8192
    input_budget_tokens: int = 6000  # max filtered diff/log size sent to the model
    max_files: int = 40
    min_llm_tokens: int = Field(default=250, ge=0)  # below this, skip Ollama and emit the deterministic skeleton


class RepoConfig(BaseModel):
    stack: str = "mixed"
    profile: str | None = None  # per-repo override of the machine default
    compression: CompressionConfig = Field(default_factory=CompressionConfig)
    checks: dict[str, list[str]] = Field(default_factory=dict)  # allowlisted Tier 0 argv checks


DEFAULT_GLOBAL_TOML = """\
# ai-wrap machine-global configuration. No secrets belong here;
# optional proxy API keys live in credentials.env next to this file.
default_profile = "6gb"

[ollama]
# Local Ollama by default. For a remote LAN/VPN host, set:
# base_url = "http://100.x.y.z:11434"
base_url = "http://localhost:11434"
connect_timeout_s = 3
read_timeout_s = 60  # inter-chunk silence cap (streaming), NOT total wall time

# --- Optional local runtime override (`llama-server` / OpenAI-compat / none) ---
# [local_runtime]
# backend = "ollama"                # ollama | openai_compat | none
# base_url = "http://127.0.0.1:8080"
# api_key_env = ""                  # env var name only; set secret in credentials.env
# embed_backend = "same"            # same | ollama | openai_compat | disabled
# embed_base_url = ""               # optional split embedding endpoint URL

# Profile for CPU-only machines or <4 GB VRAM
[profiles.cpu]
router = "qwen2.5-coder:1.5b"
coder = "qwen2.5-coder:1.5b"
heavy = "qwen2.5-coder:3b"
embed_num_gpu = 0
max_loaded_models = 1
keep_alive = "10m"

# Profile for ~4-9 GB VRAM GPUs (keeps one resident model at a time)
[profiles.6gb]
router = "llama3.2:latest"
coder = "qwen2.5-coder:1.5b"
heavy = "qwen2.5-coder:latest"
embed_num_gpu = 0
max_loaded_models = 1
keep_alive = "30m"

# Profile for ~10-19 GB VRAM GPUs or 16 GB Apple Silicon
[profiles.12gb]
router = "llama3.2:latest"
coder = "qwen2.5-coder:latest"
heavy = "qwen2.5-coder:latest"
max_loaded_models = 2
keep_alive = "30m"

# Profile for 20 GB+ VRAM GPUs or 32 GB+ Apple Silicon
[profiles.24gb]
router = "llama3.2:latest"
coder = "qwen2.5-coder:14b"
heavy = "qwen2.5-coder:14b"
max_loaded_models = 3
keep_alive = "30m"

# --- Optional proxy / routing / dashboard settings (requires `ai-wrap[proxy]`) ---

# [proxy]
# host = "127.0.0.1"  # loopback-only (127.0.0.1 | localhost | ::1)
# port = 8787

# [routing]
# preset = "balanced"         # max_quality | balanced | quota_saver
# failover_threshold = 0.85   # proactive reroute at 85% of a rolling 60-min cap
# inject_handoff = true
# local_fallback = true
# triage = true               # resident-aware local triage when heuristics are ambiguous

# [dashboard]
# cost_per_mtok = 3.0         # heuristic USD per million tokens for ROI display

# [setup]
# shell_guard = false         # opt-in PreToolUse auto-compression hooks (Antigravity + Claude Code)

# --- Optional cloud / remote providers (keys go in credentials.env, never here) ---

# [providers.claude]
# adapter = "anthropic"
# model = "claude-sonnet-4-5"
# api_key_env = "ANTHROPIC_API_KEY"
# priority = 10
# hourly_request_cap = 50
# hourly_token_cap = 200000

# [providers.gemini]
# adapter = "gemini"
# model = "gemini-2.5-pro"
# api_key_env = "GEMINI_API_KEY"
# priority = 20
# hourly_request_cap = 60
# hourly_token_cap = 250000

# [providers.remote_ollama]
# adapter = "ollama"
# base_url = "http://100.x.y.z:11434/v1"
# model = "qwen2.5-coder:latest"
# priority = 30

# --- Optional multi-window subscription / credit budgets (for `ai-wrap usage`) ---
# [subscriptions.claude_pro]
# providers = ["claude"]
# window_5h_tokens = 250000
# weekly_tokens = 2000000
# monthly_budget_usd = 20.0
# reset_day = 1
"""


def global_home() -> Path:
    override = os.environ.get(GLOBAL_ENV_VAR)
    return Path(override) if override else Path.home() / ".ai-wrap"


def global_config_path() -> Path:
    return global_home() / "config.toml"


def credentials_path() -> Path:
    return global_home() / "credentials.env"


def load_credentials() -> dict[str, str]:
    path = credentials_path()
    creds: dict[str, str] = {}
    if not path.exists():
        return creds
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        clean_val = value.strip().strip('"').strip("'")
        if key.strip() and clean_val:
            creds[key.strip()] = clean_val
    return creds


def api_key_for(env_name: str) -> str | None:
    """Resolve one secret by env var name; real env wins over credentials.env. None if unset."""
    clean = env_name.strip()
    if not clean:
        return None
    val = os.environ.get(clean)
    return val if val else load_credentials().get(clean)


def resolve_runtime_url(cfg: GlobalConfig | None = None, env: Mapping[str, str] | None = None) -> str:
    """Resolve the active local runtime chat endpoint URL (`''` when backend='none')."""
    if cfg is None or cfg.local_runtime.backend == "ollama":
        return resolve_ollama_url(cfg, env)
    if cfg.local_runtime.backend == "openai_compat":
        raw = cfg.local_runtime.base_url.strip()
        return _validate_base_url(raw, label="local_runtime.base_url") if raw else _DEFAULT_OPENAI_COMPAT_URL
    return ""


def resolve_embed_runtime(
    cfg: GlobalConfig | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[Literal["ollama", "openai_compat"], str, str] | None:
    """Resolve `(effective_backend, url, api_key_env)` for local embeddings, or None if disabled."""
    main_backend = cfg.local_runtime.backend if cfg is not None else "ollama"
    eb = cfg.local_runtime.embed_backend if cfg is not None else "same"
    if eb == "disabled" or (eb == "same" and main_backend == "none"):
        return None
    eff_backend: Literal["ollama", "openai_compat"] = main_backend if eb == "same" else eb  # type: ignore[assignment]
    explicit_embed_url = cfg.local_runtime.embed_base_url.strip() if cfg is not None else ""
    if explicit_embed_url:
        url = _validate_base_url(explicit_embed_url, label="local_runtime.embed_base_url")
    elif eff_backend == "ollama":
        url = resolve_ollama_url(cfg, env)
    elif eb == "same":
        url = resolve_runtime_url(cfg, env)
    else:
        url = _DEFAULT_OPENAI_COMPAT_URL
    key_env = (
        cfg.local_runtime.api_key_env
        if (cfg is not None and eff_backend == "openai_compat" and eb == "same" and not explicit_embed_url)
        else ""
    )
    return eff_backend, url, key_env


def load_global_config() -> GlobalConfig:
    path = global_config_path()
    if not path.exists():
        return GlobalConfig()
    try:
        with path.open("rb") as fh:
            return GlobalConfig.model_validate(tomllib.load(fh))
    except (OSError, tomllib.TOMLDecodeError, ValidationError) as exc:
        raise ConfigError(f"Invalid global config in {path}: {exc}") from exc


def _write_global_config_unlocked(*, overwrite: bool = False) -> tuple[Path, bool]:
    path = global_config_path()
    if path.exists() and not overwrite:
        return path, False
    atomic_write_text(path, DEFAULT_GLOBAL_TOML)
    return path, True


def write_global_config(*, overwrite: bool = False) -> tuple[Path, bool]:
    """Write the default global config. Returns (path, created)."""
    with _global_config_lock():
        return _write_global_config_unlocked(overwrite=overwrite)


VALID_PRESETS = ("max_quality", "balanced", "quota_saver")
_ANY_HDR_RE = re.compile(r"^\s*\[[^\]]+\]")


def _format_toml_value(value: object) -> str:
    if value is None:
        raise ConfigError("TOML value cannot be None.")
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ConfigError(f"TOML float must be finite: {value!r}")
        return str(value)
    s = str(value)
    if any(ord(c) < 0x20 or c == "\x7f" for c in s):
        raise ConfigError(f"TOML string contains invalid control characters: {s!r}")
    escaped = s.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _patch_toml_top_level(text: str, key: str, value: object) -> str:
    lines = text.splitlines(keepends=True)
    key_re = re.compile(rf"^\s*{re.escape(key)}\s*=")
    rendered = f"{key} = {_format_toml_value(value)}\n"
    first_section = next(
        (i for i, ln in enumerate(lines) if _ANY_HDR_RE.match(ln.rstrip("\r\n"))),
        len(lines),
    )
    for i in range(first_section):
        if key_re.match(lines[i]):
            lines[i] = rendered
            return "".join(lines)
    lines.insert(first_section, rendered)
    return "".join(lines)


def _upsert_section_key(lines: list[str], header_idx: int, end_idx: int, key: str, value: object) -> int:
    key_re = re.compile(rf"^\s*{re.escape(key)}\s*=")
    rendered = f"{key} = {_format_toml_value(value)}\n"
    for i in range(header_idx + 1, end_idx):
        if key_re.match(lines[i]):
            lines[i] = rendered
            return end_idx
    lines.insert(header_idx + 1, rendered)
    return end_idx + 1


def _patch_toml_section(text: str, section: str, updates: dict[str, object]) -> str:
    if not updates:
        return text
    lines = text.splitlines(keepends=True)
    hdr_re = re.compile(rf"^\s*\[{re.escape(section)}\]\s*(?:#.*)?$")
    header_idx = next((i for i, ln in enumerate(lines) if hdr_re.match(ln.rstrip("\r\n"))), None)
    if header_idx is None:
        tail = "\n".join(f"{k} = {_format_toml_value(v)}" for k, v in updates.items())
        return text.rstrip() + f"\n\n[{section}]\n{tail}\n"
    end_idx = next(
        (i for i in range(header_idx + 1, len(lines)) if _ANY_HDR_RE.match(lines[i].rstrip("\r\n"))),
        len(lines),
    )
    if not lines[header_idx].endswith("\n"):
        lines[header_idx] += "\n"
    for key, value in updates.items():
        end_idx = _upsert_section_key(lines, header_idx, end_idx, key, value)
    return "".join(lines)


def _write_validated_global_toml(path: Path, new_text: str, *, required_profile: str | None = None) -> Path:
    try:
        parsed = tomllib.loads(new_text)
        cfg = GlobalConfig.model_validate(parsed)
    except (tomllib.TOMLDecodeError, ValidationError) as exc:
        raise ConfigError(f"Refusing to write invalid TOML to {path}: {exc}") from exc
    if required_profile is not None and required_profile not in cfg.profiles:
        known = ", ".join(sorted(cfg.profiles))
        raise ConfigError(f"Unknown model profile '{required_profile}'. Available: {known}")
    atomic_write_text(path, new_text)
    return path


def set_global_preset(preset: str) -> Path:
    """Persist the routing preset in ~/.ai-wrap/config.toml via section-scoped patching."""
    if preset not in VALID_PRESETS:
        raise ConfigError(f"Unknown preset '{preset}'. Choose from {', '.join(VALID_PRESETS)}")
    path = global_config_path()
    with _global_config_lock():
        if not path.exists():
            _write_global_config_unlocked()
        new_text = _patch_toml_section(path.read_text(encoding="utf-8"), "routing", {"preset": preset})
        return _write_validated_global_toml(path, new_text)


def set_shell_guard(enabled: bool) -> Path:
    """Persist `[setup].shell_guard` in ~/.ai-wrap/config.toml via section-scoped patching."""
    path = global_config_path()
    with _global_config_lock():
        if not path.exists():
            _write_global_config_unlocked()
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ConfigError(f"Invalid global config in {path}: {exc}") from exc
        new_text = _patch_toml_section(text, "setup", {"shell_guard": bool(enabled)})
        return _write_validated_global_toml(path, new_text)


def _validate_model_arg(role: str, value: str) -> str:
    clean = value.strip()
    if not _MODEL_NAME_RE.match(clean):
        raise ConfigError(f"Invalid {role} model identifier: {value!r}")
    return clean


def _materialize_default_profiles(text: str) -> str:
    for prof_name, prof_obj in default_profiles().items():
        dumped: dict[str, object] = dict(prof_obj.model_dump(exclude_none=True))
        text = _patch_toml_section(text, f"profiles.{prof_name}", dumped)
    return text


def _collect_profile_updates(
    *,
    router: str | None,
    coder: str | None,
    heavy: str | None,
    embed_model: str | None,
) -> dict[str, object]:
    updates: dict[str, object] = {}
    for role, val in (("router", router), ("coder", coder), ("heavy", heavy), ("embed_model", embed_model)):
        if val is not None:
            updates[role] = _validate_model_arg(role, val)
    return updates


def save_profile_selection(
    profile_name: str,
    *,
    router: str | None = None,
    coder: str | None = None,
    heavy: str | None = None,
    embed_model: str | None = None,
    ollama_base_url: str | None = None,
    set_default: bool = True,
) -> Path:
    """Persist selected hardware profile + model choices atomically under lock in global config.toml."""
    clean_name = profile_name.strip()
    if not _PROFILE_NAME_RE.match(clean_name):
        raise ConfigError(f"Invalid profile name: {profile_name!r}")
    clean_url = _validate_base_url(ollama_base_url) if ollama_base_url is not None else None
    updates = _collect_profile_updates(router=router, coder=coder, heavy=heavy, embed_model=embed_model)
    path = global_config_path()
    with _global_config_lock():
        if not path.exists():
            _write_global_config_unlocked()
        try:
            text = path.read_text(encoding="utf-8")
            existing = tomllib.loads(text)
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise ConfigError(f"Invalid global config in {path}: {exc}") from exc
        if "profiles" not in existing:
            text = _materialize_default_profiles(text)
        if set_default:
            text = _patch_toml_top_level(text, "default_profile", clean_name)
        if clean_url is not None:
            text = _patch_toml_section(text, "ollama", {"base_url": clean_url})
        if updates:
            text = _patch_toml_section(text, f"profiles.{clean_name}", updates)
        return _write_validated_global_toml(path, text, required_profile=clean_name if set_default else None)


def _validated_url_pair(
    raw: str | None,
    *,
    allowed: bool,
    label: str,
    disabled_msg: str,
) -> str | None:
    if raw is None:
        return None
    clean = raw.strip()
    if clean and not allowed:
        raise ConfigError(disabled_msg)
    return _validate_base_url(clean, label=label) if clean else ""


def _validate_runtime_updates(
    cur: LocalRuntimeConfig,
    *,
    backend: str | None,
    base_url: str | None,
    api_key_env: str | None,
    embed_backend: str | None,
    embed_base_url: str | None,
) -> dict[str, object]:
    updates: dict[str, object] = {}
    eff_backend = backend.strip() if backend is not None else cur.backend
    if eff_backend not in ("ollama", "openai_compat", "none"):
        raise ConfigError(f"Unknown local_runtime backend '{eff_backend}'. Choose from ollama, openai_compat, none.")
    if backend is not None:
        updates["backend"] = eff_backend

    eff_eb = embed_backend.strip() if embed_backend is not None else cur.embed_backend
    if eff_eb not in ("same", "ollama", "openai_compat", "disabled"):
        raise ConfigError(f"Unknown embed_backend '{eff_eb}'. Choose from same, ollama, openai_compat, disabled.")
    if embed_backend is not None:
        updates["embed_backend"] = eff_eb

    new_url = _validated_url_pair(
        base_url,
        allowed=(eff_backend == "openai_compat"),
        label="local_runtime.base_url",
        disabled_msg="local_runtime.base_url applies only when backend is 'openai_compat'.",
    )
    if new_url is not None:
        updates["base_url"] = new_url
    elif backend is not None and eff_backend != "openai_compat" and cur.base_url:
        updates["base_url"] = ""

    if api_key_env is not None:
        clean_key = api_key_env.strip()
        if clean_key and not _ENV_VAR_NAME_RE.match(clean_key):
            raise ConfigError(f"Invalid env var name for local_runtime.api_key_env: {api_key_env!r}")
        updates["api_key_env"] = clean_key

    embed_enabled = not (eff_eb == "disabled" or (eff_eb == "same" and eff_backend == "none"))
    new_eurl = _validated_url_pair(
        embed_base_url,
        allowed=embed_enabled,
        label="local_runtime.embed_base_url",
        disabled_msg="local_runtime.embed_base_url cannot be set when embeddings are disabled.",
    )
    if new_eurl is not None:
        updates["embed_base_url"] = new_eurl
    return updates


def save_local_runtime(
    *,
    backend: str | None = None,
    base_url: str | None = None,
    api_key_env: str | None = None,
    embed_backend: str | None = None,
    embed_base_url: str | None = None,
) -> Path:
    """Persist `[local_runtime]` overrides atomically under global lock (CLI/TOML-only)."""
    path = global_config_path()
    with _global_config_lock():
        if not path.exists():
            _write_global_config_unlocked()
        try:
            text = path.read_text(encoding="utf-8")
            cur_cfg = GlobalConfig.model_validate(tomllib.loads(text))
        except (OSError, tomllib.TOMLDecodeError, ValidationError) as exc:
            raise ConfigError(f"Invalid global config in {path}: {exc}") from exc
        updates = _validate_runtime_updates(
            cur_cfg.local_runtime,
            backend=backend,
            base_url=base_url,
            api_key_env=api_key_env,
            embed_backend=embed_backend,
            embed_base_url=embed_base_url,
        )
        new_text = _patch_toml_section(text, "local_runtime", updates) if updates else text
        return _write_validated_global_toml(path, new_text)


def repo_config_path(repo_root: Path) -> Path:
    return repo_root / CONTEXT_DIR / "config.toml"


def load_repo_config(repo_root: Path) -> RepoConfig:
    path = repo_config_path(repo_root)
    if not path.exists():
        return RepoConfig()
    try:
        with path.open("rb") as fh:
            return RepoConfig.model_validate(tomllib.load(fh))
    except (OSError, tomllib.TOMLDecodeError, ValidationError) as exc:
        raise ConfigError(f"Invalid repo config in {path}: {exc}") from exc
