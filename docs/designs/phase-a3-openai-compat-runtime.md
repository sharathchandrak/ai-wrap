# Phase A3: Optional `llama-server` / OpenAI-Compatible Local HTTP Backend & Split Embeddings

*   **Author:** Sharath Chandra Rushi Kudikala
*   **Status:** Complete (Stages 1–3 Implemented)
*   **Date:** 2026-12-10
*   **Umbrella RFC:** [verifiable-local-offload.md](verifiable-local-offload.md)
*   **Prerequisites:** [phase-a1-deterministic-offload.md](phase-a1-deterministic-offload.md) (`87540cd`), [phase-a2-telemetry-ui-controls.md](phase-a2-telemetry-ui-controls.md) (`2dffa6f`)

--------------------------------------------------------------------------------

## Overview

`ai-wrap` preserves a 4-dependency pure-Python core (`typer`, `httpx`, `pydantic`, `rich`), strict `D5` isolation (`state/`, `compress/`, `cache/`, `telemetry/`, `system/`, `hooks.py`, and `mcp/` never import `proxy/` or `router/` and never require cloud API keys), and the `D-0007` anti-over-engineering guardrail (zero fragile IDE database scraping; zero token-burning agent bookkeeping). Phases A1 and A2 under **Spine A** (verifiable local offload, telemetry clarity, and runtime controls) delivered deterministic compression skeletons, scrubbed raw-output captures, fidelity gates, schema v2 model-partitioned semantic Q&A caching (`semantic_cache.db`), zero-network scope-separated telemetry, and on-demand CLI/MCP/UI model controls — all still targeting Ollama HTTP endpoints (`/api/chat`, `/api/embed`, `/api/tags`, `/api/ps`).

This document specifies **Phase A3**, the final increment of Spine A (external VS Code Marketplace / Open VSX `.vsix` automation, `AGENTS.md`, and `README.md` remain deferred to **Spine B**):

1.  **Local Runtime Configuration & Classifier (`src/aiorch/config.py`, `src/aiorch/proxy/credentials.py`, `src/aiorch/system/probe.py`):** Add `[local_runtime]` (`backend = "ollama" | "openai_compat" | "none"`, `base_url`, env-var-only `api_key_env`, and split `embed_backend` / `embed_base_url`), preserve backward compatibility with existing `[ollama]` TOMLs, unify zero-cost adapter classification (`is_local_adapter` for `ollama` and `openai_compat` used by telemetry and proxy quota tracking), and centralize `api_key_for()` inside `config.py` without violating `D5`.
2.  **`LocalRuntime` Protocol & Backends (`src/aiorch/compress/ollama_client.py`, `src/aiorch/compress/backend.py`):** Define `BackendCapabilities` and shared error/value types in `ollama_client.py`, extract `LocalRuntime` (4 core inference/discovery methods plus `base_url`, `capabilities`, `ensure_model`, and context-manager lifecycle) in `backend.py` alongside `OllamaBackend = OllamaClient` and `OpenAICompatBackend` (`/v1/models`, streaming SSE `/v1/chat/completions`, `/v1/embeddings`, single-model auto-resolution, and structured-output fallback), returning `None` when disabled.
3.  **Compression, Semantic Cache, Router Triage & Proxy Wiring (`compress/`, `cache/`, `router/`, `proxy/`):** Add `make_runtime()` and `make_embed_runtime()`, preserve existing monkeypatch seams (`diff_compressor`, `log_compressor`, `cache/semantic`, `router/triage`), support non-`:` OpenAI model IDs via `canonical_model_id()`, support `embed_backend = "disabled"` exact-only caching, respect `can_inspect_loaded` in `router/triage.py`, keep path-preserving `OpenAICompatAdapter` for Gemini while normalizing local `/v1` URLs in `proxy/adapters/factory.py`, and rebuild retired `adapter_map["local"]` clients safely across `proxy/app.py` and `proxy/engine.py`.
4.  **Capability-Gated Discovery, CLI, Doctor & Three-Surface UIs (`status.py`, `system/`, `cli_monitors.py`, `mcp/`, `ui/mcp-app/`, `extensions/vscode/`, `proxy/dashboard.py`):** Expose runtime/embed metadata and capabilities (`can_switch_model`, `can_switch_embed`, `can_pull`, `can_embed`) in zero-network `status_report()["models"]` and on-demand `probe_local_models()`, support split chat/embed verification, keep `build_doctor_checks()` network-free, add CLI-only `ai-wrap models runtime`, reject runtime/URL/key fields in MCP `app_set_models`, and gate model pickers and pull hints across all three UI surfaces.

--------------------------------------------------------------------------------

## The Problem

1.  **Hardcoded Ollama URLs & payloads:** `compress/ollama_client.py`, `proxy/adapters/factory.py`, and `system/probe.py` assume Ollama paths (`/api/chat`, `/api/tags`, `/api/ps`, `/api/embed`). Users running `llama.cpp`'s `llama-server`, LM Studio, vLLM, or LocalAI — or running CPU-only with no local LLM (`backend = "none"`) — cannot configure their runtime without editing code or tolerating 2-second connection timeouts.
2.  **Single-model-per-port coupling on `llama-server`:** Unlike Ollama (which swaps models per `"model"` field), `llama-server` typically binds one chat GGUF per port (`:8080`) without `--embeddings` loaded on the same port. Coupling chat and embeddings to one URL breaks either compression or `semantic_cache.db` unless `embed_backend` and `embed_base_url` can be split or disabled.
3.  **`:latest` & `generic` ID mismatches:** `canonical_ollama_tag()` appends `:latest` to bare names (`llama-3.2-3b`), and `OpenAICompatAdapter._should_keep_requested_model()` overrides any requested model lacking `:` or `/` — breaking OpenAI-compatible model IDs across cache partitioning and proxy passthrough.
4.  **Silent URL, subpath & capability mismatches:** Existing `ai-wrap models` and IDE pickers assume `ollama pull` hints and multi-model switching always work, `_validate_base_url()` accepts userinfo/query strings, and RFC 3986 leading-slash paths drop `/v1` and proxy subpath prefixes.

--------------------------------------------------------------------------------

## Architecture & Flow

```mermaid
flowchart TD
    Cfg["Global Config TOML (local_runtime, ollama, profiles)"]
    Cfg -->|"resolve_runtime_url()"| RFactory["compress/service.py make_runtime()"]
    Cfg -->|"resolve_embed_runtime()"| EFactory["compress/service.py make_embed_runtime()"]

    RFactory -->|"backend = ollama"| OllamaRt["OllamaClient (OllamaBackend alias)"]
    RFactory -->|"backend = openai_compat"| OpenAIRt["OpenAICompatBackend (v1 SSE + embeddings)"]
    RFactory -->|"backend = none"| DisabledRt["None (zero sockets, skeleton only)"]

    OllamaRt --> Comp["compress/ (skeleton + optional overlay)"]
    OpenAIRt --> Comp
    DisabledRt -->|"skip LLM overlay"| Comp

    OllamaRt --> Triage["router/triage.py (capabilities.can_inspect_loaded)"]
    OpenAIRt --> Triage
    DisabledRt -->|"return cloud immediately"| Triage

    EFactory -->|"ollama or openai_compat"| Cache["cache/semantic.py (exact match then vector lookup)"]
    EFactory -->|"None (embed_backend = disabled)"| Cache

    Cfg -->|"build_adapters / _maybe_reload_config"| Proxy["proxy/adapters/factory.py + app.py"]
    Cfg -->|"0-network static metadata"| Status["status_report().models + BackendCapabilities"]
    RFactory --> Models["system/models.py + probe.py + wizard.py"]
    EFactory --> Models
```

--------------------------------------------------------------------------------

## Goals vs. Non-Goals

### Goals
*   Optional support for OpenAI-compatible local HTTP servers (`llama-server`, LM Studio, vLLM, LocalAI) and explicit deterministic-only mode (`backend = "none"`), keeping Ollama as the out-of-the-box default.
*   Independent `make_runtime()` and `make_embed_runtime()` resolution supporting split `embed_backend` / `embed_base_url` and exact-only `embed_backend = "disabled"`.
*   Preservation of the 4-dependency core, `D5` isolation (`state/`, `compress/`, `cache/`, `telemetry/`, `system/`, `hooks.py`, `mcp/` never import `proxy/` or `router/`), `D-0007` passive zero-token rules, zero-network `status_report()`, existing test monkeypatch seams, and CLI/TOML-only SSRF guards.

### Non-Goals
*   In-process C++/CUDA inference bindings (`llama-cpp-python`), native wheels (`sqlite-vec`, `numpy`, `tree-sitter`), or auto-spawning/supervising local server processes.
*   Exposing `backend`, `base_url`, `embed_backend`, `embed_base_url`, or `api_key_env` edits over MCP tools or web UIs.
*   Distribution automation, VS Code `.vsix` publishing, `AGENTS.md`, or `README.md` overhaul (deferred to Spine B).

--------------------------------------------------------------------------------

## Open Questions

*Resolved architectural decisions:*

1.  **When `backend = "ollama"`, should `local_runtime.base_url` override `[ollama].base_url`?**
    *   *Resolution:* No. Keep `[ollama].base_url` and `OLLAMA_HOST` as the single source of truth when `backend = "ollama"`; `local_runtime.base_url` applies only when `backend = "openai_compat"`. Similarly, reuse `cfg.ollama.connect_timeout_s` and `cfg.ollama.read_timeout_s` instead of duplicating timeout fields on `[local_runtime]`.
2.  **Should `make_runtime()` return a `DisabledRuntime` object or `None` when `backend = "none"`?**
    *   *Resolution:* Return `None` (symmetric with `make_embed_runtime() -> LocalRuntime | None`). Every caller (`run_hybrid_overlay`, `triage`, `proxy/adapters/factory.py`, `probe_local_models`) explicitly checks `None` before opening sockets, eliminating a dead wrapper class. Keep `OllamaBackend = OllamaClient` as an importable alias in `compress/backend.py`.
3.  **How should `api_key_env` behave with split `embed_base_url`?**
    *   *Resolution:* Keep one `api_key_env` field on `LocalRuntimeConfig` and inherit it for embeddings **only** when `embed_backend == "same"` and `embed_base_url == ""`. Separate `embed_base_url` or explicit `embed_backend` never receives the chat bearer token (avoiding accidental credential leakage and an unused extra config knob).
4.  **Should `store_qa()` permit exact-only cache entries when `embed_backend = "disabled"`?**
    *   *Resolution:* Yes, and only when `resolve_embed_runtime(cfg)` returns `None`. Writing `(model="exact_only", dim=0, prefix_scheme="exact_only", embedding=b"")` enables normalized exact caching without an embedding server while raising `OllamaOfflineError` when a configured embedding server is unreachable.

--------------------------------------------------------------------------------

## Critical User Journeys (CUJs)

*   **CUJ 1 — Single-Model `llama-server` on `:8080`:** User runs `llama-server -m qwen2.5-coder-7b-q4_k_m.gguf --port 8080`, sets `ai-wrap models runtime --backend openai_compat --url http://127.0.0.1:8080 --embed-backend disabled`, and runs `ai-wrap compress diff`, `ai-wrap doctor`, and `ai-wrap serve`. `OpenAICompatBackend.ensure_model()` sees one model via `GET /v1/models`, auto-resolves it without a `404` on legacy `"llama3.2:latest"` defaults, skips `/api/embed`, and UIs display the active server model read-only without `ollama pull` hints.
*   **CUJ 2 — Split `llama-server` Chat (`:8080`) + Local Ollama Embeddings (`:11434`):** User sets `ai-wrap models runtime --backend openai_compat --url http://127.0.0.1:8080 --embed-backend ollama`, keeping chat generation on `llama-server` and `nomic-embed-text` semantic caching on Ollama. `can_switch_model` is `false` (chat pinned by `llama-server`) while `can_switch_embed` is `true`, so both `switch_profile_models()` and the IDE UIs allow switching `embed_model` against Ollama while displaying `router`/`coder` read-only.
*   **CUJ 3 — Multi-Model LM Studio / vLLM (`:1234` / `:8000`):** `GET /v1/models` returns multiple model IDs (including non-`:` IDs like `"Qwen/Qwen2.5-Coder-7B-Instruct"` or `"llama-3.2-3b"`). `probe_local_models()` promotes `can_switch_model = True`, UI pickers are enabled in MCP App and VS Code, and `ai-wrap cache` partitions vectors without appending `:latest`.
*   **CUJ 4 — Explicit Zero-LLM Mode (`backend = "none"`):** User runs `ai-wrap models runtime --backend none` on a CPU laptop. `compress diff` / `compress log` emit deterministic skeletons with zero network sockets, `doctor` reports `PASS` (deterministic mode), `router/triage.py` routes directly to cloud, `providers["local"]` is omitted, and UI scan controls stay disabled.

--------------------------------------------------------------------------------

## Component Design Specifications

### 1. Local Runtime Config, URL Sanitization & Secret Helpers (`src/aiorch/config.py`, `src/aiorch/proxy/credentials.py`, `src/aiorch/system/probe.py`)

#### Shared D5-Safe Credential Lookup (`config.py`, `proxy/credentials.py`, `probe.py`)
*   Move `credentials_path()`, `load_credentials()` (reading UTF-8 with `errors="replace"` and treating empty `KEY=` values as unset/omitted), and `api_key_for(env_name: str)` into `config.py`. Re-export them from `proxy/credentials.py` for existing proxy callers, and reuse `load_credentials()` inside `system/probe.py:_cloud_keys_present()` (`bool(env.get(k)) or bool(file_creds.get(k))`).

#### `LocalRuntimeConfig` & TOML Schema (`config.py`)
```python
_ENV_VAR_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_DEFAULT_OPENAI_COMPAT_URL = "http://127.0.0.1:8080"

class LocalRuntimeConfig(BaseModel):
    backend: Literal["ollama", "openai_compat", "none"] = "ollama"
    base_url: str = ""        # used when backend == "openai_compat"; empty -> http://127.0.0.1:8080
    api_key_env: str = ""     # env var NAME only; validated by _ENV_VAR_NAME_RE
    embed_backend: Literal["same", "ollama", "openai_compat", "disabled"] = "same"
    embed_base_url: str = ""  # optional split embedding endpoint URL
```
*   Add `local_runtime: LocalRuntimeConfig = Field(default_factory=LocalRuntimeConfig)` to `GlobalConfig` so legacy `~/.ai-wrap/config.toml` files load with `backend="ollama"`, `embed_backend="same"`, and `[ollama]` defaults intact.
*   Add a Pydantic `@model_validator(mode="after")` on `LocalRuntimeConfig` validating every non-empty `base_url` and `embed_base_url` via `_validate_base_url()` and every non-empty `api_key_env` against `_ENV_VAR_NAME_RE` (`raise ValueError(...)`, wrapped into `ConfigError` by `load_global_config()`), preventing raw tokens (`sk-...`) or malformed URLs in `config.toml`.
*   Add commented `[local_runtime]` documentation inside `DEFAULT_GLOBAL_TOML` while preserving `tests/test_config.py:68-75` assertions.

#### Canonical TOML Examples
```toml
# 1. Single-model llama-server on :8080 with embeddings disabled
[local_runtime]
backend = "openai_compat"
base_url = "http://127.0.0.1:8080"
embed_backend = "disabled"

# 2. Split llama-server chat (:8080) + Ollama embeddings (:11434)
[local_runtime]
backend = "openai_compat"
base_url = "http://127.0.0.1:8080"
embed_backend = "ollama"

# 3. Deterministic-only mode (no local LLM network calls)
[local_runtime]
backend = "none"
embed_backend = "disabled"

# 4. Optional proxy provider (`[providers.<name>]` configures optional HTTP proxy failover targets)
#    `priority` sets tier-2 failover order (lower = preferred); `api_key_env` names a credentials env var.
[providers.llama_workstation]
adapter = "openai_compat"
base_url = "http://100.x.y.z:8080/v1"
model = "qwen2.5-coder-7b-q4_k_m"
priority = 30
```

#### URL Validation, `/v1` Normalization & Runtime Resolvers (`config.py`)
*   **`_normalize_host_and_port(candidate: str, *, had_scheme: bool, default_port: int | None) -> str | None`:** Shared sanitizer extracted from `resolve_ollama_url()` (`config.py:143-179`). Rejects control chars, whitespace, non-HTTP(S) schemes, empty `netloc` or missing hostname (`"http://:8080"`), userinfo (`parsed.username is not None or parsed.password is not None or "@" in parsed.netloc`), `?query`, and `#fragment`; normalizes wildcard hosts (`""`, `"0.0.0.0"`, `"::"`) to `"localhost"`; preserves the `had_scheme` port rule so `https://ollama.example.com` keeps no implicit `:11434` (`tests/test_config.py:107`).
*   **`_validate_base_url(url: str, *, label: str = "runtime base_url") -> str`:** Raises `ConfigError` whenever `_normalize_host_and_port()` rejects an explicit configured URL (rejecting embedded userinfo, query strings, fragments, and control characters) and returns the normalized URL without trailing slashes.
*   **`normalize_openai_v1_url(url: str) -> str`:** Calls `_validate_base_url(url)`, strips trailing slashes, and appends `"/v1"` iff `parsed.path.rstrip("/")` does not end with `"/v1"`. Preserves subpath prefixes (`"http://127.0.0.1:8080/llm"` -> `"http://127.0.0.1:8080/llm/v1"`).
*   **`resolve_runtime_url(cfg: GlobalConfig | None = None, env: Mapping[str, str] | None = None) -> str`:**
    *   `cfg is None` or `cfg.local_runtime.backend == "ollama"`: delegates directly to `resolve_ollama_url(cfg, env)`.
    *   `backend == "openai_compat"`: returns `_validate_base_url(cfg.local_runtime.base_url)` if non-empty, else `_DEFAULT_OPENAI_COMPAT_URL` (`"http://127.0.0.1:8080"`).
    *   `backend == "none"`: returns `""`.
*   **`resolve_embed_runtime(cfg: GlobalConfig | None = None, env: Mapping[str, str] | None = None) -> tuple[Literal["ollama", "openai_compat"], str, str] | None`:**
    *   Returns `(effective_backend, url, key_env)` or `None`.
    *   `main_backend = cfg.local_runtime.backend if cfg else "ollama"`, `eb = cfg.local_runtime.embed_backend if cfg else "same"`.
    *   If `eb == "disabled"` or (`eb == "same"` and `main_backend == "none"`): returns `None`.
    *   `eff_backend`: `main_backend` when `eb == "same"` else `eb`.
    *   `url`: if `cfg` and `cfg.local_runtime.embed_base_url.strip()`, return `_validate_base_url(cfg.local_runtime.embed_base_url)`; else if `eff_backend == "ollama"`, return `resolve_ollama_url(cfg, env)`; else if `eb == "same"`, return `resolve_runtime_url(cfg, env)`; else return `_DEFAULT_OPENAI_COMPAT_URL`.
    *   `key_env`: `cfg.local_runtime.api_key_env` if `eff_backend == "openai_compat" and eb == "same" and not cfg.local_runtime.embed_base_url.strip()`, else `""`.
*   **Unified Local Classifier (`config.py`):** Update `is_local_adapter(adapter: str) -> bool` to `return adapter in {"ollama", "openai_compat"}`, matching `[local_runtime].backend` with zero redundant aliases. Used by telemetry quota isolation (`telemetry/db.py`, `telemetry/usage.py`), status aggregation (`status.py`), and proxy routing (`proxy/engine.py`, `proxy/adapters/factory.py`) so zero-cost local turns never pollute cloud quota windows.
*   **Locked Config Writer (`config.py`):** Add `save_local_runtime(*, backend=None, base_url=None, api_key_env=None, embed_backend=None, embed_base_url=None) -> Path` under `_global_config_lock()` + `_write_validated_global_toml()`: passing `""` explicitly clears an optional string field (`base_url`, `api_key_env`, `embed_base_url`); passing a non-empty `--url` when the resulting `backend` is `"ollama"` or `"none"`, or a non-empty `--embed-url` when the resulting `embed_backend` is `"disabled"`, raises `ConfigError` rather than persisting a dead override. Switching away from `"openai_compat"` with `base_url=None` clears stale `local_runtime.base_url = ""`.

### 2. `LocalRuntime` Protocol, `BackendCapabilities` & `OpenAICompatBackend` (`src/aiorch/compress/ollama_client.py`, `src/aiorch/compress/backend.py`)

To avoid any circular top-level import or extra helper module, shared error classes, dataclasses (`RunStats`, `ChatResult`, `BackendCapabilities`), and helpers live in `src/aiorch/compress/ollama_client.py` (alongside `OllamaClient`), and `src/aiorch/compress/backend.py` imports **one-way** from `ollama_client.py`. Because `LocalRuntime` is a static `typing.Protocol`, `ollama_client.py` never imports `backend.py`.

*   **Canonical Model Identifiers (`ollama_client.py`):**
    *   Keep `canonical_ollama_tag(model: str)` intact for Ollama tags.
    *   Add `canonical_model_id(model: str, *, backend: str = "ollama") -> str`: returns `canonical_ollama_tag(model)` when `backend == "ollama"`, and `model.strip()` verbatim otherwise (preserving OpenAI-compatible IDs like `"Qwen/Qwen2.5-Coder-7B-Instruct"` or `"llama-3.2-3b"` without `:latest`).
*   **Shared Error & Value Hierarchy (`ollama_client.py`, re-exported in `backend.py`):**
    *   Keep `OllamaError`, `OllamaOfflineError`, `ModelNotFoundError`, `StructuredOutputError`, `RunStats`, `ChatResult`, `_strip_think_and_fences()`, and parameterized `_validate_float_vec(vec, source=...)`. Re-export them from `backend.py` alongside aliases `LocalRuntimeError = OllamaError` and `RuntimeOfflineError = OllamaOfflineError`.
*   **`BackendCapabilities` (`ollama_client.py`, re-exported in `backend.py`):**
    ```python
    @dataclass(frozen=True)
    class BackendCapabilities:
        backend: Literal["ollama", "openai_compat", "none"]
        can_pull: bool
        can_inspect_loaded: bool
        can_switch_model: bool
        can_switch_embed: bool
        can_embed: bool

        def to_dict(self) -> dict[str, object]:
            return {
                "backend": self.backend,
                "can_pull": self.can_pull,
                "can_inspect_loaded": self.can_inspect_loaded,
                "can_switch_model": self.can_switch_model,
                "can_switch_embed": self.can_switch_embed,
                "can_embed": self.can_embed,
            }
    ```
    *   `build_capabilities(cfg: GlobalConfig, *, installed_count: int = 0) -> BackendCapabilities`: deterministic capability builder shared by `status_report()`, `probe_local_models()`, and backends:
        *   `embed_spec = resolve_embed_runtime(cfg)`: `can_embed = embed_spec is not None`, `can_switch_embed = (embed_spec is not None and (embed_spec[0] == "ollama" or (embed_spec[0] == "openai_compat" and (backend == "openai_compat" and installed_count > 1 if embed_spec[0] == backend and embed_spec[1] == resolve_runtime_url(cfg) else False))))` (when split `embed_backend == "openai_compat"`, promoted by `probe_local_models()` if `len(embed_listed) > 1`).
        *   `backend == "ollama"`: `can_pull=True, can_inspect_loaded=True, can_switch_model=True`.
        *   `backend == "openai_compat"`: `can_pull=False, can_inspect_loaded=False, can_switch_model=(installed_count > 1)`.
        *   `backend == "none"`: `can_pull=False, can_inspect_loaded=False, can_switch_model=False` (note: if a split `embed_backend` is configured alongside `backend == "none"`, `can_embed` and `can_switch_embed` remain accurately populated for the active embedding runtime while chat controls stay disabled).
*   **`LocalRuntime` Protocol (`backend.py`):** 4 core inference/discovery RPC methods (`list_models`, `loaded_models`, `chat_structured`, `embed`) plus `base_url`, `capabilities`, `ensure_model(self, model: str) -> str`, `close()`, `__enter__()`, `__exit__()`. Note: Protocol stub ellipses carry `# pragma: no cover` for branch coverage clarity.
*   **`OllamaClient` & Alias (`ollama_client.py`, `backend.py`):**
    *   Add `@property def capabilities(self) -> BackendCapabilities` returning the Ollama preset, memoize `self._cached_models: list[str] | None = None` in `ensure_model()` or keep `ensure_model(self, model: str) -> str` checking `canonical_ollama_tag(model)` against `list_models()` (raising `ModelNotFoundError` when `installed` is absent or empty; returning `model` on match). Export `OllamaBackend = OllamaClient` in `backend.py`.
*   **`OpenAICompatBackend` (`compress/backend.py`):**
    *   **RFC 3986 Trailing-Slash `httpx.Client` Base URL:** Store `self.base_url = normalize_openai_v1_url(base_url)` and configure `self._client = httpx.Client(base_url=f"{self.base_url}/", headers=headers, timeout=httpx.Timeout(read_timeout, connect=connect_timeout), transport=transport)`. All calls use relative paths (`"models"`, `"chat/completions"`, `"embeddings"`), preserving `/v1` and subpath prefixes. Send `Authorization: Bearer <api_key>` only when `api_key` is non-empty.
    *   **`list_models() -> list[str]`:** Sends `GET "models"`. Maps `ConnectError` / `TimeoutException` / `>= 500` to `RuntimeOfflineError`; `401` / `403` to `LocalRuntimeError("Authentication failed ...")`; remaining `4xx` or malformed JSON/payload to `LocalRuntimeError`. Returns sorted unique non-empty `data[].id` entries and memoizes `self._cached_models = result` (`is not None`).
    *   **`loaded_models() -> set[str]`:** Returns `set()` (zero network calls; `can_inspect_loaded = False`).
    *   **`ensure_model(model: str) -> str`:** Uses memoized `self._cached_models` if set; otherwise fetches `"models"` via internal `_fetch_models_raw()` returning `(status_code, models)`. On HTTP `404` or `405` (servers exposing `/embeddings` or `/chat/completions` without `/models`), returns `model` without raising; maps any other error identically to `list_models()`.
        *   If `listed` is empty: returns `model`.
        *   If `model` matches any entry `m` in `listed` verbatim OR (when single-segment with no `"/"`) `canonical_ollama_tag(model) == canonical_ollama_tag(m)`: returns `m` verbatim.
        *   If `len(listed) == 1` (single-model server such as `llama-server`): returns `listed[0]` as the effective server-pinned model.
        *   If `len(listed) > 1` with no match: raises `ModelNotFoundError(f"Model '{model}' is not served on {self.base_url}. Available: {', '.join(listed[:8])}")`.
    *   **`chat_structured(...) -> tuple[T, RunStats, int]`:**
        *   Signature matches `OllamaClient.chat_structured` (`model`, `system`, `user`, `response_model`, `num_ctx=8192`, `keep_alive="30m"`, `num_predict=1024`), ignoring Ollama-only options (`num_ctx`, `keep_alive`) in the OpenAI request body.
        *   Calls `effective_model = self.ensure_model(model)` (uses memoized `self._cached_models` if already resolved by caller).
        *   Streams `POST "chat/completions"` with `stream=True`, `stream_options={"include_usage": True}`, `temperature=0.2`, `max_tokens=num_predict`, and `response_format={"type": "json_schema", "json_schema": {"name": response_model.__name__, "schema": response_model.model_json_schema(), "strict": True}}`, preserving inter-chunk silence `read_timeout` and `ttft_ms` per ADR-001 **Guardrail G3** (streaming read timeout applies between chunks to avoid cold-load aborts).
        *   **Explicit HTTP Status & `400`/`422` Compatibility State Machine:**
            *   `404` -> `ModelNotFoundError`.
            *   `401` / `403` -> `LocalRuntimeError` (authentication failed).
            *   `429` or `>= 500` -> `RuntimeOfflineError` (triggers offline skeleton fallback in callers).
            *   `400` / `422` -> inspect excerpt (`<= 400` chars). If body indicates context overflow (`"context"`, `"n_ctx"`, `"too many tokens"`), raise `LocalRuntimeError` immediately without retry. Otherwise maintain two independent one-shot flags (`can_downgrade_schema = True`, `can_drop_stream_options = True`) persisted into any G2 validation retry: if `"stream_options"` appears in body and `can_drop_stream_options`, drop `stream_options` and set `can_drop_stream_options = False`; else if `can_downgrade_schema`, switch `response_format` to `{"type": "json_object"}` and set `can_downgrade_schema = False`; else if `can_drop_stream_options`, drop `stream_options` and set `can_drop_stream_options = False`; else raise `LocalRuntimeError`. Remaining `4xx` -> `LocalRuntimeError`.
        *   **SSE & Non-SSE Parsing Guards:** Read lines wrapping `httpx.HTTPError` / `TimeoutException` as `RuntimeOfflineError` and invalid JSON as `LocalRuntimeError`. Accept `line.startswith("data:")` (`line[5:].strip()`) up to `[DONE]`; detect in-stream `"error"` JSON dicts and raise `LocalRuntimeError`; safely extract `choices = data.get("choices") or []` and `(choices[0].get("delta") or {}).get("content") or ""` (never indexing empty usage-only `choices`); parse `usage = data.get("usage") or {}` (`prompt_tokens`, `completion_tokens`). If HTTP `200` returns non-SSE `application/json`, extract `choices[0].message.content` and `usage`.
        *   Validate extracted text via `_strip_think_and_fences()` + `response_model.model_validate_json()`, allowing at most **one corrective validation retry** per **Guardrail G2** (2 total schema attempts before raising `StructuredOutputError`).
    *   **`embed(..., keep_alive: str = "5m", num_gpu: int | None = None) -> list[list[float]]`:** Accepts `keep_alive` and `num_gpu` for signature parity with `cache/semantic.py` (ignoring them in the OpenAI payload), calls `effective_model = self.ensure_model(model)`, posts `POST "embeddings"` (`{"model": effective_model, "input": inputs}`), maps HTTP errors deterministically (`404` -> `ModelNotFoundError`; `429` or `>= 500` except `501`, plus `ConnectError`/`TimeoutException` -> `RuntimeOfflineError`; `400`/`401`/`403`/`501`/remaining `4xx` -> `LocalRuntimeError`), sorts `data` by `index` (defaulting to list position), verifies `len(embeddings) == (1 if isinstance(inputs, str) else len(inputs))`, and validates vectors via `_validate_float_vec(..., source=f"POST {self.base_url}/embeddings")`.

### 3. Service, Semantic Cache, Router Triage & Proxy Integration

#### Compression Service (`src/aiorch/compress/service.py`, `diff_compressor.py`, `log_compressor.py`)
*   Add `make_runtime(cfg: GlobalConfig | None = None, *, connect_timeout: float | None = None, read_timeout: float | None = None) -> OllamaClient | OpenAICompatBackend | None`:
    *   Loads `cfg = cfg or load_global_config()`, resolves timeouts `ct = connect_timeout or cfg.ollama.connect_timeout_s` and `rt = read_timeout or cfg.ollama.read_timeout_s`.
    *   `backend == "none"` -> returns `None`.
    *   `backend == "openai_compat"` -> returns `OpenAICompatBackend(resolve_runtime_url(cfg), api_key=api_key_for(cfg.local_runtime.api_key_env), connect_timeout=ct, read_timeout=rt)`.
    *   `"ollama"` -> returns `OllamaClient(resolve_ollama_url(cfg), connect_timeout=ct, read_timeout=rt)`.
*   Add `make_embed_runtime(cfg: GlobalConfig | None = None, *, connect_timeout: float | None = None, read_timeout: float | None = None) -> OllamaClient | OpenAICompatBackend | None`: loads `cfg = cfg or load_global_config()`, calls `resolved = resolve_embed_runtime(cfg)`, and returns `None` when disabled, or constructs `OllamaClient` or `OpenAICompatBackend`.
*   **Preserving Compression Test Monkeypatches:** Update `service.make_client()` to delegate directly to `make_runtime()`, keep `diff_compressor.py` and `log_compressor.py` importing and passing `client_factory=make_client` (so tests patching `diff_compressor.make_client` or `log_compressor.make_client` remain intact while live calls route to `OpenAICompatBackend` or `None`), and set `run_hybrid_overlay`'s default `client_factory=make_runtime`.
    *   In `_try_overlay()`: resolve `active = client if client is not None else client_factory()`. When `active is None`: append `"deterministic mode: local LLM backend is disabled ('none')"` (distinct from `OFFLINE_NOTE_PREFIX` so `ai-wrap resume --distill` skips offline warning text) and return `""` (`outcome.model` remains `"deterministic"`).
    *   When `active is not None`: compute `ensure_fn = getattr(active, "ensure_model", None)`, resolve `effective_model = (ensure_fn(req.model) if callable(ensure_fn) else None) or req.model`, pass `model=effective_model` to `chat_structured()`, and assign `outcome.model = effective_model` (preserving compatibility with `None`-returning duck-typed test mocks).

#### Semantic Cache Partitioning & Disabled Mode (`src/aiorch/cache/semantic.py`)
*   Keep `from aiorch.compress.service import make_client, make_embed_runtime, resolve_active_profile` and save `_DEFAULT_MAKE_CLIENT = make_client`.
*   Add `_safe_embed_identity(root: Path, cfg: GlobalConfig | None = None) -> tuple[str, str, int | None]`: loads `cfg = cfg or load_global_config()`, returns `("exact_only", "exact_only", None)` when `resolve_embed_runtime(cfg)` is `None`; otherwise resolves `profile` via `resolve_active_profile(root, global_cfg=cfg)` and returns `(canonical_model_id(profile.embed_model, backend=eff_backend), prefix_scheme_for_model(profile.embed_model), profile.embed_num_gpu)`. Update `prefix_scheme_for_model(model)` (`semantic.py:82`) from `canonical_ollama_tag(model).lower()` to `model.strip().lower()`.
*   Add `_resolve_embed_client(client: OllamaClient | OpenAICompatBackend | None)` returning `client` if not `None`, else `make_client()` if `make_client is not _DEFAULT_MAKE_CLIENT` (preserving `tests/test_mcp_server.py:271`), else `make_embed_runtime()`.
*   Unify `store_qa()` and `lookup_qa()` model resolution inside `_try_embed_text(root, text, *, is_query, client=None)`:
    *   Resolves `active_client = _resolve_embed_client(client)`. When `active_client is None`: returns `None` without opening sockets.
    *   Determines `eff_backend = getattr(getattr(active_client, "capabilities", None), "backend", "ollama")`, resolves `effective_model = (active_client.ensure_model(embed_model) if eff_backend == "openai_compat" else embed_model)` via `getattr` fallback for mocks, sets `canon_model = canonical_model_id(effective_model, backend=eff_backend)` and `scheme = prefix_scheme_for_model(effective_model)`, formats input with `format_embed_input(text, model=effective_model, is_query=is_query)`, and embeds.
    *   `store_qa()`: if `_try_embed_text()` returns `None` (`embed_backend == "disabled"` with no test mock), inserts `(model="exact_only", dim=0, prefix_scheme="exact_only", embedding=b"")`; otherwise stores `(canon_model, len(vec), scheme, _pack_vec(vec))` (propagating `OllamaOfflineError` if an active embedding server is down).
    *   `lookup_qa()`: runs Pass 1 (`_normalize_question`) first across active `(namespace, head_sha)` rows without opening any socket; on Pass 2, calls `_try_embed_text()`: returns `None` if `None` or on `OllamaError` (including `RuntimeOfflineError`, `ModelNotFoundError`, `400`/`501`); queries `WHERE namespace = ? AND head_sha = ? AND model = ? AND dim = ? AND prefix_scheme = ?` using the exact same `canon_model` and `scheme` as `store_qa()`.
*   Update `cache_stats()` to load `cfg = load_global_config()` and report `_safe_embed_identity(root, cfg)` (stays zero-network, so single-model `openai_compat` users should set `embed_model` to their server ID or inspect partitions via `partitions`), and update `clear_cache(..., model=...)` (loading `cfg = load_global_config()` before calling `resolve_embed_runtime(cfg)`) to preserve `"exact_only"` verbatim and match `model IN (clean, canonical_ollama_tag(clean))` when `embed_spec is None` or `openai_compat`. Keep `format_embed_input()` accepting raw `model` directly.

#### Router Triage (`src/aiorch/router/triage.py`)
*   Preserve test monkeypatches (`tests/test_router.py:71` patching `aiorch.router.triage.make_client` and `tests/test_router.py:122,131` patching `aiorch.router.triage.OllamaClient`): store `_DEFAULT_MAKE_CLIENT` and `_DEFAULT_OLLAMA_CLIENT`.
*   If `global_cfg is None`: use `make_client()` if patched, else `make_runtime()`.
*   If `global_cfg is not None`: if `global_cfg.local_runtime.backend == "ollama"` or `OllamaClient is not _DEFAULT_OLLAMA_CLIENT`, construct via `triage.py`'s `OllamaClient(resolve_ollama_url(global_cfg), ...)`; else call `make_runtime(global_cfg)`.
*   When returned client is `None`: return `("cloud", "triage-disabled-no-local-backend")` with zero sockets.
*   Check `caps = getattr(client, "capabilities", None)`: only query `loaded_models()` when `(caps is None or caps.can_inspect_loaded)` and `profile.max_loaded_models <= 1`. Invoke `chat_structured(model=triage_model, ...)` directly without calling `ensure_model()` inside `triage.py` (preserving `tests/test_router.py:104-136`; `OpenAICompatBackend.chat_structured()` resolves single-model IDs internally).

#### Proxy Adapters, Engine & Hot Reload (`src/aiorch/proxy/adapters/openai_compat.py`, `factory.py`, `engine.py`, `router/rules.py`, `proxy/app.py`)
*   In `proxy/adapters/openai_compat.py`:
    *   Validate/strip trailing slash via `clean = _validate_base_url(base_url)` (do **not** append `/v1` inside `OpenAICompatAdapter.__init__`, preserving Gemini `https://generativelanguage.googleapis.com/v1beta/openai` and `tests/test_adapters.py:124`) and set `httpx.Client(base_url=f"{clean}/", ...)` using relative `"chat/completions"`.
    *   Update `_CLOUD_OR_SENTINEL_MODELS = {"auto", "local", "default", "ollama", "generic"}` and keep `_CLOUD_MODEL_PREFIXES = ("claude-", "gemini-", "gpt-", "o1", "o3", "o4")`. Update `_should_keep_requested_model(requested)`: after rejecting empty strings, sentinels, and cloud prefixes, keep IDs containing `:`, `/`, `-`, `.gguf`, or when `not self.model`, passing through OpenAI-compat IDs like `"llama-3.2-3b"` while keeping simple sentinel test names mapped to `self.model`.
*   In `proxy/adapters/factory.py`:
    *   For `"local"`: omit `adapters["local"]` when `cfg.local_runtime.backend == "none"`. Otherwise build `OpenAICompatAdapter` with `base_url=normalize_openai_v1_url(resolve_runtime_url(cfg))`, `model=profile.coder`, and `api_key=api_key_for(cfg.local_runtime.api_key_env) if cfg.local_runtime.backend == "openai_compat" else None`.
    *   In `cfg.providers`: Gemini uses `adapter = "gemini"` (passing through `OpenAICompatAdapter` without `/v1` normalization). Support `adapter in {"ollama", "openai_compat"}` via `OpenAICompatAdapter`, normalizing URL with `normalize_openai_v1_url(...)`: if `provider.base_url` is set, normalize it; else if `provider.adapter == "ollama"`, normalize `resolve_ollama_url(cfg)`; else normalize `(resolve_runtime_url(cfg) or _DEFAULT_OPENAI_COMPAT_URL)`. Pass `api_key=api_key_for(provider.api_key_env)`.
*   In `router/rules.py` & `proxy/engine.py`:
    *   Extend `build_chain(tier, providers, routing, *, adapters: Mapping[str, object] | None = None)` preserving 3-positional-arg test calls (`tests/test_router.py:60-62`). Omit `"local"` from chains when `adapters is not None and "local" not in adapters`, and guard `resolve_forced("local", ...)` when `"local" not in adapters` (`RoutingError("Provider 'local' is disabled or not configured.")`). Update `engine.py:_select_chain()` (`L195`) to pass `adapters=adapters` into `build_chain(...)`.
*   In `proxy/app.py`:
    *   Store `retired_adapters: list = []` closed during `lifespan` shutdown (never closing an old `httpx.Client` synchronously while active requests/SSE streams may still reference it), iterate `list(adapter_map.items())` in `/health` and `/v1/models`, and inside `_maybe_reload_config()` (called on `/api/status` and chat ingress when `watch_config=True`), rebuild or pop `adapter_map["local"]` whenever `[local_runtime]` or `ollama.base_url` changes, syncing `cfg.local_runtime = disk_cfg.local_runtime`.

### 4. Status, Model Registry, Doctor, CLI & MCP Boundary (`status.py`, `system/models.py`, `system/probe.py`, `system/wizard.py`, `cli_monitors.py`, `mcp/tools.py`)

*   **Zero-Network `status_report()` (`src/aiorch/status.py`):**
    *   When `cfg.local_runtime.backend == "none"`, omit `"local"` from `status_report()["providers"]` (preserve any manually recorded global cooldowns).
    *   Inside `_models_summary()`, retain all Phase A2 keys (`active_profile`, `profile_source`, `router`, `coder`, `heavy`, `embed_model`, `ollama_base_url` = `resolve_ollama_url(cfg)`, `cache_partition` dict) and add zero-network fields:
        *   `backend`: `cfg.local_runtime.backend`
        *   `base_url`: `resolve_runtime_url(cfg)` (`""` when `"none"`)
        *   `embed_backend`: `embed_spec[0]` if `embed_spec` else `"disabled"`
        *   `embed_base_url`: `embed_spec[1]` if `embed_spec` else `""`
        *   `capabilities`: `build_capabilities(cfg).to_dict()` (`can_embed = embed_spec is not None`, `can_switch_model` / `can_switch_embed` reflecting static backend defaults).
        *   `cache_partition`: `{"model": "exact_only", "prefix_scheme": "exact_only"}` when `embed_spec is None`, else `{"model": canonical_model_id(profile.embed_model, backend=embed_spec[0]), "prefix_scheme": prefix_scheme_for_model(profile.embed_model)}`.
*   **On-Demand Probe & Model Switching (`src/aiorch/system/models.py`):**
    *   Keep `_make_probe_client(cfg)` strictly **1-argument** preserving existing test monkeypatches (`tests/test_mcp_server.py:468`), delegating internally to `make_runtime(cfg, connect_timeout=min(2.0, cfg.ollama.connect_timeout_s), read_timeout=2.0)`. Add separate `_make_embed_probe_client(cfg)` delegating to `make_embed_runtime(cfg, connect_timeout=min(2.0, cfg.ollama.connect_timeout_s), read_timeout=2.0)`.
    *   Update `probe_local_models(root, *, check_ollama=True, client=None, cfg=None)` to return additive `backend`, `base_url`, `embed_backend`, `embed_base_url`, `embed_reachable: bool | None`, `embed_error: str | None`, and `capabilities`:
        *   Compute `is_split = embed_spec is not None and (embed_spec[0] != backend or embed_spec[1] != base_url)`.
        *   If `not check_ollama`: skip all live HTTP probes (`reachable=False, error=None, embed_reachable=None`).
        *   If `check_ollama`: probe main runtime via `_make_probe_client(active_cfg)` unless `backend == "none"`, and if `is_split` and `client is None`, also probe `_make_embed_probe_client(active_cfg)` (`embed_reachable=True/False`, filtering Ollama embed models via `is_embed_model()` and keeping all served OpenAI-compat IDs when split `embed_backend == "openai_compat"`).
        *   Compute `capabilities = build_capabilities(active_cfg, installed_count=len(installed))` (updating `can_switch_embed = True` when split `embed_backend == "openai_compat"` and `len(split_embed_models) > 1`), and return empty catalog suggestions whenever `not capabilities.can_pull`.
    *   Update `switch_profile_models(..., verify_installed=True, client=None)`:
        *   Partition requested updates into chat slots (`router`, `coder`, `heavy`) and `embed_model`.
        *   When `verify_installed=True`:
            *   If updating chat slots: reject `backend == "none"` (`ConfigError("Local LLM backend is disabled ('none'); pass --force to pin profile labels manually.")`); for `openai_compat`, query `installed = active.list_models()` via `_make_probe_client` and reject as server-pinned **only** if `len(installed) <= 1`; validate via `canonical_model_id(val, backend=backend)`.
            *   If updating `embed_model`: reject `embed_backend == "disabled"` (`ConfigError`); otherwise probe `_make_embed_probe_client` if `is_split and client is None`, else `_make_probe_client(global_cfg)` (preserving 1-arg monkeypatches on non-split updates), and verify against `canonical_model_id(val, backend=eff_embed_backend)`.
        *   Parameterize missing-model `ConfigError` text (`Run: ollama pull {val}` only when that role's effective backend is `"ollama"`, else `Model '{val}' is not served on {url}.`), update `old_part` / `new_part` using `canonical_model_id(..., backend=eff_embed_backend)`, and omit `cache_notice` when `embed_backend == "disabled"`.
*   **Probe & Doctor Integration (`src/aiorch/system/probe.py`, `src/aiorch/system/wizard.py`):**
    *   Keep `build_doctor_checks(root, report, cfg=...)` **strictly zero-network** (preserving `tests/test_setup_wizard.py` guarantees).
    *   Add optional `local_runtime: dict[str, object] | None = None` on `MachineReport` (`to_dict()` includes it when `local_runtime` is set or `None`). Inside `probe_machine(root, *, check_ollama=True, cfg=None, ..., ollama_client_factory=None, runtime_client_factory: Callable[[], LocalRuntime | None] | None = None)` — importing `probe_local_models` lazily inside the function to avoid `probe -> models -> recommender -> probe` top-level cycles:
        *   If `not check_ollama`: set `OllamaStatus(..., reachable=False, error="skipped")` and `local_runtime = probe_local_models(root, check_ollama=False, cfg=active_cfg)`.
        *   If `check_ollama`: when `backend == "ollama"` and `not is_split`, run `probe_ollama()` as today and build `local_runtime` from its result without a second HTTP round-trip; otherwise skip `:11434` in `probe_ollama()` unless `embed_backend == "ollama"`, and run `probe_local_models(root, check_ollama=True, client=runtime_client_factory() if runtime_client_factory else None, cfg=active_cfg)` once.
    *   Inside `wizard.py:build_doctor_checks()`: inspect `report.local_runtime` + `active_cfg` (treating `report.ollama.error == "skipped"` as skipped rather than unreachable when `--no-ollama` ran under `openai_compat`):
        *   `backend == "none"` -> `PASS` (`"Deterministic-only mode enabled (local LLM backend disabled)"`). If a split `embed_backend` is configured alongside `"none"`, report its reachability too (`WARN` if `check_ollama` ran and `embed_reachable is False`).
        *   `backend == "openai_compat"` -> `PASS` when reachable (reports served model ID(s) without requiring the `ollama` binary), `WARN` when unreachable or when `embed_reachable is False`.
        *   When `api_key_env` is configured and `base_url` is `http://` with a host outside `_LOOPBACK_HOSTS` (`127.0.0.1`, `localhost`, `::1`), emit `"WARN"` advising `https://` or loopback/SSH tunneling to prevent cleartext bearer tokens.
*   **CLI & MCP Controls (`src/aiorch/cli_monitors.py`, `src/aiorch/mcp/tools.py`):**
    *   In `cli_monitors.py`: update `_render_models_inventory()` to display `Backend`, `URL`, `Embed`, and served/installed model IDs. Add `ai-wrap models runtime` (`--path`, `--backend`, `--url`, `--api-key-env`, `--embed-backend`, `--embed-url`, `--json`; errors emitted via `_emit_models_error()`): with no mutation flags, displays/returns resolved `[local_runtime]` (`{"backend", "base_url", "api_key_env", "embed_backend", "embed_base_url"}`); with mutation flags, calls `save_local_runtime(...)` (rejecting mismatched dead flags per §1) and prints `{"ok": True, "backend": ..., "base_url": ..., "api_key_env": ..., "embed_backend": ..., "embed_base_url": ...}` when `--json` is passed.
    *   In `mcp/tools.py`: keep `_MODEL_SET_KEYS = {"path", "profile", "router", "coder", "embed_model"}`, verify rejections of `backend`, `base_url`, `embed_backend`, `embed_base_url`, `api_key_env`, `ollama_base_url`, `heavy`, `verify_installed`; update `_app_probe_models()` summary text to `Backend={inventory['backend']} | Profile={inventory['active_profile']} ...`.

### 5. Capability-Gated Three-Surface UIs (`ui/mcp-app/`, `extensions/vscode/`, `src/aiorch/proxy/dashboard.py`)

*   Resolve effective capabilities identically across TypeScript UIs:
    `const caps = modelsInventory?.capabilities ?? report.models?.capabilities;` (defaulting missing flags to Ollama defaults for legacy mocks).
*   Display `backend` badge (`ollama` | `openai_compat` | `none`), `base_url`, and `embed_backend` / `embed_base_url` (or `"Embeddings: disabled (exact cache only)"`). Replace hardcoded `"Ollama reachable/offline"` and `"Scanned Ollama (...)"` status banners (`app.ts` and `dashboard.ts:564-569`) with `${backend} reachable/offline` (when `backend === "none"`, show `"Deterministic-only mode (no local LLM)"` if `caps?.can_embed === false`, or `"Deterministic-only chat (split embeddings active)"` if `caps?.can_embed === true`).
*   Add explicit `scanBtn.id = "scan-models-btn"` in `extensions/vscode/src/dashboard.ts`.
*   Gate controls independently per CUJ 2:
    *   Chat roles (`router`, `coder`): enabled when `caps?.can_switch_model !== false`; otherwise display configured/served model(s) read-only (`"Server-pinned chat model — switch on server or edit [profiles.*] via CLI"`).
    *   Embedding role (`embed_model`): enabled when `caps?.can_switch_embed !== false && caps?.can_embed !== false`; disabled/hidden otherwise.
    *   `#save-models-btn`: disabled whenever neither chat nor embed pickers are editable, or when `!hasPendingModelChanges()` (preserve disabled state inside `app.ts:setBusy`/`syncWorkspaceButtons` and `dashboard.ts:applyDisabled`).
    *   `#scan-models-btn`: disabled whenever `backend === "none" && caps?.can_embed !== true` inside `app.ts:syncWorkspaceButtons` and `dashboard.ts:applyDisabled` (allowing scans when `backend === "none"` is paired with split embeddings).
    *   `Copy: ollama pull ...` buttons: rendered only when `caps?.can_pull !== false`.
*   **MCP App (`ui/mcp-app/src/app.ts` -> `src/aiorch/mcp/assets/status_app.html`):** Keep `<!doctype html>`, zero `<select>`/`<datalist>` (`tests/test_mcp_server.py:309`), `"app_set_preset"`, and `< 1 MB` (`tests/test_packaging.py:38`).
*   **VS Code (`extensions/vscode/src/extension.ts`, `dashboard.ts`):** Status bar tooltip includes `backend`, `base_url`, and `embed_backend`/`embed_base_url`; verify with `npm run typecheck && npm run compile`.
*   **Proxy Dashboard (`src/aiorch/proxy/dashboard.py`):** Display `models.backend`, `models.base_url`, and `models.embed_backend` read-only via `.textContent` inside `#models-info`.

--------------------------------------------------------------------------------

## Alternatives Considered

### Alternative A: Unify Proxy `OpenAICompatAdapter` and `OpenAICompatBackend` into One Class
*   **Pros:** Eliminates two separate `httpx.Client` classes targeting `/chat/completions`.
*   **Cons:** **Violates D5.** `proxy/adapters/openai_compat.py` depends on proxy-only `AdapterResult` byte streams, rate-limit header capture, and cloud auth (`ANTHROPIC_API_KEY` / `GEMINI_API_KEY`), whereas `compress/backend.py` must run inside the 4-dependency D5-isolated core with strict Pydantic validation and G2 retries.
*   **Reason for Rejection:** Keep separate thin HTTP clients while sharing `normalize_openai_v1_url()`, `_validate_base_url()`, and `api_key_for()` inside `config.py`.

### Alternative B: Probe `/v1/embeddings` Capability During `status_report()`
*   **Pros:** Detects whether `llama-server` was launched with `--embeddings`.
*   **Cons:** Violates the **0-network `status_report()`** invariant (stalling 15s VS Code polls) and computes speculative embeddings on read-only status checks.
*   **Reason for Rejection:** Infer `can_embed = resolve_embed_runtime(cfg) is not None` deterministically from config, fail open to `None` inside `lookup_qa()` on HTTP `400`/`404`/`501`/offline errors, and run explicit reachability probes only via `doctor` / `ai-wrap models`.

### Alternative C: Expose `[local_runtime]` Edits over MCP `_APP_ONLY_META` Tools
*   **Pros:** Interactive endpoint switching from IDE sidebars.
*   **Cons:** `_APP_ONLY_META` is a client-side UI visibility hint (`mcp/server.py`); allowing MCP calls to rewrite arbitrary URLs or `api_key_env` exposes SSRF / code-diff exfiltration via prompt injection.
*   **Reason for Rejection:** Keep all URL, backend, and key-env mutations strictly CLI (`ai-wrap models runtime`) and TOML-only.

--------------------------------------------------------------------------------

## Risks & Mitigations

*   **OpenAI-compatible dialect quirks (`json_schema`, `stream_options`, `choices: []`, `<think>` tags):** *Mitigation:* Guard empty `choices` / `None` deltas, handle non-SSE JSON fallback, execute deterministic `can_downgrade_schema` / `can_drop_stream_options` retries while failing fast on context-overflow `400`s, keep G2 validation retry + `_strip_think_and_fences()`, and fall back to deterministic skeletons on `LocalRuntimeError`.
*   **Credential leakage & SSRF in TOML / split endpoints:** *Mitigation:* Reject userinfo/query/fragment in `_validate_base_url()`, enforce `_ENV_VAR_NAME_RE` on `api_key_env`, never forward `api_key_env` to split `embed_base_url`, warn in `doctor` on non-loopback `http://` + auth, and block MCP mutations.
*   **Test monkeypatch regression & proxy hot-reload race:** *Mitigation:* Preserve exact monkeypatch seams in `diff_compressor.py`, `log_compressor.py`, `semantic.py`, `router/triage.py`, and `system/models.py`; store replaced adapters in `retired_adapters` until `lifespan` shutdown; iterate `list(adapter_map.items())`; assert `request.url.path == "/v1/..."` and `Gemini /v1beta/openai/chat/completions` explicitly in unit tests.

--------------------------------------------------------------------------------

## Non-Functional Requirements

### Security & Privacy
*   **SSRF & Credential Isolation:** `app_set_models` rejects `backend`, `base_url`, `embed_backend`, `embed_base_url`, `api_key_env`, `ollama_base_url`, `heavy`, and `verify_installed`; `_validate_base_url()` rejects userinfo/query/fragment/control chars; `LocalRuntimeConfig` rejects raw keys via `_ENV_VAR_NAME_RE`; no API keys or prompt payloads enter telemetry SQLite or status outputs.

### Performance & Latency
*   **Zero-Network Status & Bounded Probes:** `status_report()` executes 0 sockets and 0 GPU subprocesses; `probe_local_models()` uses 2s timeouts and skips HTTP probes when `backend == "none"` (unless split embed is enabled) or `check_ollama=False`; `probe_machine()` avoids double `:11434` probes and skips `:11434` when unused; `OpenAICompatBackend` memoizes `list_models()` once per instance and preserves G3 streaming inter-chunk timeouts.

### Rollout & Rollback
*   **Backward Compatibility & Schema Stability:** Existing `~/.ai-wrap/config.toml` files lacking `[local_runtime]` load with `backend="ollama"`, `embed_backend="same"`; `semantic_cache.db` schema v2 requires no schema bump; `status_report()` changes are additive. Disabling or rolling back requires zero data migration.

--------------------------------------------------------------------------------

## Detailed Phased Implementation Plan

### Stage 1: Config, `LocalRuntime` HTTP Backend & Core Service/Cache/Router/Proxy Integration
*   **Create:** `src/aiorch/compress/backend.py`, `tests/test_backend.py`
*   **Modify:** `src/aiorch/config.py`, `src/aiorch/proxy/credentials.py`, `src/aiorch/compress/ollama_client.py`, `src/aiorch/compress/service.py`, `src/aiorch/compress/diff_compressor.py`, `src/aiorch/compress/log_compressor.py`, `src/aiorch/cache/semantic.py`, `src/aiorch/router/triage.py`, `src/aiorch/router/rules.py`, `src/aiorch/proxy/adapters/factory.py`, `src/aiorch/proxy/adapters/openai_compat.py`, `src/aiorch/proxy/engine.py`, `src/aiorch/proxy/app.py`, `src/aiorch/system/probe.py` (`_cloud_keys_present` reuse), `tests/test_config.py`, `tests/test_ollama_client.py`, `tests/test_adapters.py`, `tests/test_cache.py`, `tests/test_router.py`, `tests/test_proxy_app.py`
*   **Stage 1 Gate:** Offline tests covering `OpenAICompatBackend` (SSE `choices: []`, `request.url.path == "/v1/..."`, `json_schema` -> `json_object`/no-`stream_options` fallback, context-overflow fail-fast, `/v1/embeddings` index ordering, single-model auto-resolution, `401`/`403`/`404`/`429`), `OllamaClient` (`OllamaBackend`), `backend="none"` deterministic short-circuit, Gemini `/v1beta/openai` preservation, split `embed_base_url` without token leakage, `embed_backend="disabled"` exact cache, `is_local_adapter`, `_maybe_reload_config()`, `D5` AST import guard, and `ruff check .`.

### Stage 2: Status, Model Registry, Probe, Doctor, CLI & MCP Boundary
*   **Modify:** `src/aiorch/status.py`, `src/aiorch/system/models.py`, `src/aiorch/system/probe.py`, `src/aiorch/system/wizard.py`, `src/aiorch/cli_monitors.py`, `src/aiorch/mcp/tools.py`, `tests/test_status.py`, `tests/test_models.py`, `tests/test_probe.py`, `tests/test_setup_wizard.py`, `tests/test_cli.py`, `tests/test_mcp_server.py`
*   **Stage 2 Gate:** Verify zero-network `status_report()["models"]` capabilities and `cache_partition`, split-embed `probe_local_models` + `switch_profile_models` (including multi-model `len > 1` `openai_compat` switching and `--force` / missing-model messages), zero-network `build_doctor_checks()` (`openai_compat`, `--no-ollama` honored, split embed warning, `backend="none"`, non-loopback `http://` + auth warning), CLI `ai-wrap models` / `ai-wrap models runtime` (`""` reset, dead-flag `ConfigError`, `--json`), MCP `_app_set_models` rejection of runtime/URL/key fields, and `ruff check .`.

### Stage 3: Capability-Gated Three-Surface UIs, Strict E2E & Docs Sync
*   **Modify:** `ui/mcp-app/src/app.ts`, `src/aiorch/mcp/assets/status_app.html`, `extensions/vscode/src/extension.ts`, `extensions/vscode/src/dashboard.ts`, `src/aiorch/proxy/dashboard.py`, `tests/test_dashboard.py`, `tests/test_mcp_server.py`, `tests/test_packaging.py`, `scripts/e2e_lifecycle.py` (add offline Phase A3 checks: `models runtime --backend none`, `status --json` `capabilities`, deterministic `compress diff`, restoring `ollama`), `docs/designs/verifiable-local-offload.md`, `docs/designs/phase-a3-openai-compat-runtime.md`, `.ai-context/ARCHITECTURE.md`, `.ai-context/DECISIONS.md` (`D-0012`)
*   **Stage 3 Gate:** `npm run typecheck && npm run build` (`ui/mcp-app/`), `npm run typecheck && npm run compile` (`extensions/vscode/`), `status_app.html < 1 MB` & zero `<select>`/`<datalist>` (`tests/test_mcp_server.py:309`), full `pytest -q`, branch coverage per Verification Plan below, `uv build`, `scripts/e2e_lifecycle.py --strict --use-dev` (`0 FAIL`, `0 WARN`), and `uv run ai-wrap validate`.

--------------------------------------------------------------------------------

## Verification Plan

All checks execute offline with zero live cloud calls:

1.  **Lint & Formatting:** `uv run ruff check .` (`0` errors, Ruff `C901 <= 10`) and `uv run ruff format --check` across all touched and created Python files (`0` formatting drift).
2.  **Full Test Suite & Branch Coverage:** `uv run pytest -q`, plus `uv run --no-sync --with pytest-cov pytest tests/test_backend.py tests/test_config.py tests/test_models.py tests/test_cache.py tests/test_status.py -q --cov=aiorch.compress.backend --cov=aiorch.config --cov=aiorch.system.models --cov-branch --cov-report=term-missing` confirming **100% branch coverage** on `aiorch.compress.backend` (excluding `# pragma: no cover` on `LocalRuntime(Protocol)` stubs), on `aiorch.config` runtime/URL functions (`LocalRuntimeConfig`, `is_local_adapter`, `_normalize_host_and_port`, `_validate_base_url`, `normalize_openai_v1_url`, `resolve_runtime_url`, `resolve_embed_runtime`, `save_local_runtime`), and on `aiorch.system.models`.
3.  **Invariant Guards:** AST check proving zero `proxy/` or `router/` imports across `state/`, `compress/`, `cache/`, `telemetry/`, `system/`, `hooks.py`, and `mcp/`; zero-socket `status_report()` and `build_doctor_checks()`; `_app_set_models` rejecting all runtime/URL/key/heavy fields; `status_app.html < 1 MB` without `<select>`/`<datalist>`; `pyproject.toml` staying at 4 core dependencies.
4.  **TS UI Builds, Packaging & Strict E2E:** Both TS builds, `uv build`, `uv run python scripts/e2e_lifecycle.py --strict --use-dev` (`0 FAIL`, `0 WARN`), and `uv run ai-wrap validate` (`OK .ai-context/ is valid`).

--------------------------------------------------------------------------------

## Implementation & Enhancement Progress

| Item | Status | Notes |
| :--- | :--- | :--- |
| Phase A1 (Stages 1–3) | Complete (`87540cd`) | Deterministic skeletons, captures, fidelity gate, SQLite v3, hook receipts |
| Phase A2 (Stages 1–3) | Complete (`2dffa6f`) | Scope-separated telemetry, cache v2, locked config, model pickers, UI CSP |
| Phase A3 Design & Review | Approved | 7/7 EGM Goldfish PASS (`docs/designs/phase-a3-openai-compat-runtime.md`, ADR `D-0012`) |
| Phase A3 Stage 1: Core runtime, config & proxy | Complete | `compress/backend.py`, `ollama_client.py`, `config.py`, `credentials.py`, `service.py`, `semantic.py`, `router/`, `proxy/`, `tests/test_backend.py` |
| Phase A3 Stage 2: Status, models, doctor & CLI/MCP | Complete | `status.py`, `models.py`, `probe.py`, `wizard.py`, `cli_monitors.py`, `mcp/tools.py` |
| Phase A3 Stage 3: Capability UIs, E2E & Docs | Complete | `ui/mcp-app/`, `status_app.html`, `extensions/vscode/`, `proxy/dashboard.py`, `e2e_lifecycle.py`, docs & `.ai-context/` |
| Future: Spine B (Distribution & Docs) | Deferred | VS Code Marketplace / Open VSX `.vsix` releases, `AGENTS.md`, `README.md` |

--------------------------------------------------------------------------------

## Additional Resources

*   Umbrella RFC: [verifiable-local-offload.md](verifiable-local-offload.md)
*   Unified Architecture & Guardrails (`G2`, `G3`, `D5`): [adr-001-unified-architecture.md](../adr-001-unified-architecture.md) and [ARCHITECTURE.md](../../.ai-context/ARCHITECTURE.md)
*   Phase A1 Design: [phase-a1-deterministic-offload.md](phase-a1-deterministic-offload.md)
*   Phase A2 Design: [phase-a2-telemetry-ui-controls.md](phase-a2-telemetry-ui-controls.md)
*   Architectural Decisions (`D-0001`–`D-0011`): [DECISIONS.md](../../.ai-context/DECISIONS.md)

--------------------------------------------------------------------------------

## Future Improvements

*   **Spine B (separate distribution brief):** Automate VS Code Marketplace and Open VSX `.vsix` build/release workflows, add `AGENTS.md` shim generation target, and rewrite `README.md` around plain-English deterministic offload and local runtime workflows.
