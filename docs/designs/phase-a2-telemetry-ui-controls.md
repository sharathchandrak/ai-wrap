# Phase A2: Scope-Separated Telemetry, Partitioned Semantic Cache, Config Locking, Model Pickers, and Three-Surface UI Updates

*   **Author:** Sharath Chandra Rushi Kudikala
*   **Status:** Implemented (Stages 1–3 Complete; Verification Passed)
*   **Date:** 2026-12-10
*   **Umbrella RFC:** [verifiable-local-offload.md](verifiable-local-offload.md)
*   **Prerequisite:** [phase-a1-deterministic-offload.md](phase-a1-deterministic-offload.md) (Implemented in commits `87540cd` / `7da674c`)

--------------------------------------------------------------------------------

## Overview

Phase A1 (`87540cd`) delivered deterministic-first diff, log, and Tier 0 compression, scrubbed bounded captures, SQLite schema v3 (`compression_runs`), history and capture pruning, and `.ai-context/local/last_hook.json` hook receipts. Developers viewing `ai-wrap` through its three UI surfaces (**Antigravity MCP App**, **VS Code Extension and Webview**, and the optional **Proxy Web Dashboard**) or switching local models still encounter conflated repository/global metrics, unpartitioned cache vectors, unlocked global configuration writes, and unsafe or ambiguous UI controls.

This document specifies **Phase A2**, the second independently releasable increment under the Spine A roadmap ([verifiable-local-offload.md](verifiable-local-offload.md)):

1.  **Scope-separated telemetry and zero-network status:** Exclude local and Ollama providers from global cloud quota tracking, replace split local/cloud telemetry in `status_report()` with a single SQLite pass emitting `offload` alongside compatible projected `roi` keys, expose active `models` and `last_hook.json` receipts without network I/O, and reload modified global config in the live proxy `/api/status` endpoint.
2.  **Model-partitioned semantic cache (`semantic_cache.db` v2):** Migrate `qa_cache` atomically under cross-process locking, canonicalize Ollama `:latest` tags alongside future Phase A3 filenames, partition cosine similarity strictly by `(namespace, head_sha, model, dim, prefix_scheme)` with model-family prompts, fail open to a cache miss after offline normalized exact matching, and add automatic bounded plus explicit `--stale` pruning.
3.  **Locked global configuration and injection defense:** Serialize `~/.ai-wrap/config.toml` writes under a thread lock plus bounded retry file lock, harden profile/model identifiers and TOML value serialization against nested-table corruption and CLI flag injection, preserve global `default_profile` on repo-pinned model edits, and enforce Python-side allowlists on MCP model writes.
4.  **On-demand model discovery and switching:** Provide fail-open Ollama tag/resident discovery and installed-model switching with copyable pull hints across CLI (`ai-wrap models`, `ai-wrap models set`) and app-only MCP tools (`app_probe_models`, `app_set_models`).
5.  **Three-surface UI clarity and safety updates:** Update the Antigravity MCP App, VS Code Extension/Webview, and Proxy Web Dashboard with `This Repo · All-Time` vs. `All Repos · 24h` scope badges, unambiguous non-`"Offload"` copy, startup hook status, an in-DOM preview/confirm drawer for `Send handoff to chat`, separated `Switch IDE` vs. cooldown actions, collapsed inactive proxy presets, interactive 3-role model pickers, and per-request nonced HTTP CSP headers on `/dashboard`.

### System Context & Glossary

*   **Deployment modes:** Developers on subscription plans commonly run `ai-wrap` in **subscription mode** (no API keys; IDE hooks and MCP tools run locally while chat turns stay inside subscription IDEs such as Antigravity, Claude Code, Cursor, or VS Code + Cline). Users with cloud API keys can optionally run `ai-wrap serve`, a loopback FastAPI proxy routing chat completions and tracking cloud spend.
*   **Model roles & hardware VRAM profiles:** Global `~/.ai-wrap/config.toml` defines hardware VRAM profile presets (such as `cpu`, `6gb`, `12gb`, and `24gb`) with four model slots: `router` (small fast triage/summarization/guardrail model), `coder` (code/diff summarization model), `heavy` (high-context reasoning model, CLI/TOML-only in Phase A2), and `embed_model` (vector embedding model). Repositories may pin `[profile]` in `.ai-context/config.toml`.
*   **`Tier 0` checks:** Local lint, format, typecheck, and test commands (`ai-wrap check` / MCP `run_tier0`) executed deterministically with zero cloud tokens.
*   **`shim`:** A gitignored rule file (`.claude/CLAUDE.local.md`, `.cursor/rules/ai-wrap.mdc`, `.clinerules/ai-wrap.md`) managed by `ai-wrap` so different IDEs automatically read current `.ai-context/` project state.
*   **`handoff` & `cooldown`:** Portable session state (`.ai-context/HANDOFF.md` / `SESSION_STATE.json`) shared when hitting a rate limit on one IDE/provider (recording an optional `cooldown` window in `~/.ai-wrap/telemetry.db`) and switching to another.
*   **`Routing Preset`:** Proxy-only balancing mode (`max_quality`, `balanced`, `quota_saver`) governing upstream provider selection inside `ai-wrap serve`.
*   **`MCP App` & `_APP_ONLY_META`:** A single-file HTML/TypeScript UI (`ui/mcp-app` compiled to `src/aiorch/mcp/assets/status_app.html`) rendered inside a sandboxed host iframe via MCP. `_APP_ONLY_META = {"ui": {"visibility": ["app"]}}` hides helper tools from the agent's visible tool picker, though protocol callers can still invoke registered tools directly unless validated in Python (`mcp/server.py:143-164`).
*   **`prefix_scheme`:** Embedding-model-specific instruction prefix prepended before `/api/embed` (for example, `search_query: ` and `search_document: ` for Nomic models vs. empty strings for `all-minilm`).
*   **`SSRF` & `CSP` / `nonce`:** Server-Side Request Forgery (an untrusted caller repointing `ollama_base_url` to probe internal endpoints or exfiltrate inputs) and Content Security Policy requiring a per-render cryptographic `nonce` in HTTP response headers (`script-src 'nonce-...'`, `frame-ancestors 'none'`, zero inline event handlers or un-nonced scripts).
*   **Governance boundaries:** **`D5`** isolates core packages (`state/`, `compress/`, `cache/`, `telemetry/`, `system/`, `hooks.py`, `mcp/`) from ever importing `proxy/` or `router/` or requiring cloud keys; **`D-0007`** bans fragile scraping of private IDE databases or cloud-token telemetry busywork ([DECISIONS.md](../../.ai-context/DECISIONS.md)). **`Spine A`** (Phases A1–A3) covers local offload and telemetry; **`Spine B`** covers Marketplace/extension distribution and README/onboarding docs.

--------------------------------------------------------------------------------

## The Problem

Code inspection of the post-Phase A1 codebase confirms six concrete defects and UX hazards:

1.  **Local traffic pollutes global cloud usage (`telemetry/db.py:454-472`, `telemetry/usage.py:219-460`):** `record_request()` writes HTTP 200 rows into global `~/.ai-wrap/telemetry.db:quota_events` without checking `not local_flag`, and neither `usage_report()`, `_subscription_windows()`, nor `detect_runaway_loops()` filters out `"local"` or configured `ollama`-adapter providers. Local proxy traffic inflates `24h usage` cloud token counts and runaway alerts, while `usage_ratio()` checks quota caps against uncapped local adapters.
2.  **Conflated `roi` math, duplicate DB reads, and silent client crash risk (`status.py:30-176`, `extension.ts:168-172`, `proxy/dashboard.py:83-87`, `mcp/tools.py:264-283`):** `roi_metrics()` computes `offload_ratio` strictly from optional proxy `request_log` rows (`0%` or `100%` for subscription users), counts local compression GPU compute (`prompt_tokens + eval_tokens`) inside `est_cost_saved_usd` and `savings_daily.compression_tokens` (`telemetry/db.py:341`), drops legacy v2 rows if `net_tokens_saved or legacy` short-circuits instead of summing, ignores Phase A1's `net_tokens_saved` and `last_hook.json` receipt, and ignores `savings_daily.tier0_runs`. Moreover, `_status_tool_result()` prints legacy `offload={pct}% | saved=${saved:.4f}` into agent tool responses, while `extension.ts:168-172` and `proxy/dashboard.py:83-87` call `.toLocaleString()` and `.toFixed(4)` on `roi` fields without null guards—so removing legacy `roi` keys breaks older clients. Meanwhile `status.py:120` sets `providers["local"]["model"] = cfg.profile().coder`, ignoring `.ai-context/config.toml` repo profile overrides.
3.  **Cross-model cache vector corruption and offline lookup failures (`cache/semantic.py:27-256`):** `semantic_cache.db` lacks `PRAGMA user_version` and `file_lock()`. `lookup_qa()` filters only `WHERE namespace = ? AND head_sha = ?`, loads `embedding` BLOBs unconditionally, strips punctuation destructively if normalized naively, mixes cosine spaces across embedding models, omits `:latest` canonicalization, hardcodes Nomic `search_document:`/`search_query:` prefixes for `mxbai-embed-large` and `all-minilm`, leaves stale `head_sha` rows unpruned, and raises `OllamaError` on non-exact lookups when Ollama is stopped.
4.  **Unlocked global config writes and injection hazards (`config.py:342-465`):** `write_global_config()`, `set_global_preset()`, and `save_profile_selection()` mutate `~/.ai-wrap/config.toml` without `file_lock()`. `_format_toml_value()` turns `None` into `"None"` and passes `\n`/`\r`/control characters unrejected; `_patch_toml_section()` builds `[profiles.<name>]` without blocking `.` (which creates nested TOML tables); `save_profile_selection()` unconditionally overwrites top-level `default_profile` (or loses `default_profile` when `[profiles.*]` does not exist yet in TOML); and `_APP_ONLY_META` provides UI hiding only—not server-side SSRF enforcement (`mcp/server.py:143-164`).
5.  **Missing safe model controls, slow GPU probe trap, and stale proxy config (`system/probe.py`, `system/recommender.py`, `proxy/app.py:230-260`):** No CLI command or UI picker displays configured `router`, `coder`, and `embed_model` slots or lets users switch installed Ollama tags without manual TOML edits. Calling `probe.recommend_profile()` inside a UI click handler requires `detect_gpus()` (spawning `powershell.exe` on Windows); `recommender._BUILTIN_CATALOG` has no `"heavy"` key; and `_register_dashboard_routes()` (`/api/status` inside `proxy/app.py:230-233`) passes startup-frozen `cfg`, causing `extension.ts` and `proxy/dashboard.py` to overwrite disk model changes on the next poll until proxy restart.
6.  **Unsafe UI controls and popup blockers (`ui/mcp-app/`, `extensions/vscode/`, `tests/test_mcp_server.py:301`):**
    *   `Send handoff to chat` (`ui/mcp-app/src/app.ts:534-548`) posts immediately on single click with no preview/confirmation (`window.confirm()` is blocked in sandboxed MCP App iframes).
    *   `Switch & Resume` in both `app.ts:630-640` and `dashboard.ts:257-259` (via `extension.ts:404`) sends `cooldown_provider` silently whenever the provider input is populated.
    *   `Routing Preset` renders prominently in subscription-only IDEs when proxy mode is unused; `status_app.html` explicitly bans native `<select>`/`<datalist>` popups (`tests/test_mcp_server.py:301`); and VS Code background 15-second ticks unconditionally reset `state.busy = false` and snap collapsible `<details>` state.

--------------------------------------------------------------------------------

## Goals

*   **Scope-separated telemetry with single-pass accuracy and compatibility:** Isolate local and Ollama traffic from global cloud quotas, project both canonical `offload` and compatible `roi` metrics from one local SQLite snapshot, refresh proxy config on disk changes, and keep `status_report()` 100% network-free.
*   **Partitioned, fail-open semantic cache v2:** Atomically migrate `semantic_cache.db` to schema v2 under cross-process locking, canonicalize Ollama tags without breaking `.gguf` filenames, apply per-family embedding prompts, restrict cosine matching strictly to matching partitions, fail open to cache misses after offline exact matching, and bound cache growth via TTL and `--stale` pruning.
*   **Deadlock-free config locking and injection defense:** Serialize global `config.toml` writes under a thread lock plus non-blocking retry file lock, reject unsafe TOML characters and CLI-flag-like names, preserve sibling profiles and global `default_profile` on repo-pinned edits, and validate MCP model writes in Python.
*   **Fast on-demand 3-role model control:** Ship CLI and app-only MCP model discovery/switching backed by 2-second fail-open Ollama probes (no GPU subprocesses), installed-tag enforcement, copyable pull commands, CLI-only `--heavy`, and cache-partition notices on embedding switches.
*   **Clear, safe three-surface UIs:** Update the MCP App, VS Code Extension/Webview, and Proxy Dashboard with explicit scope labels, zero standalone `"Offload"` UI copy, startup hook badges, an in-DOM send-handoff drawer, separated cooldown actions, collapsed inactive proxy presets, surface-appropriate 3-role pickers, poll-safe client state, and nonced HTTP CSP headers.

--------------------------------------------------------------------------------

## Non-Goals

*   **Phase A3 local HTTP runtime abstraction:** `llama-server` / OpenAI-compatible HTTP endpoints, split `embed_base_url`, and non-`:` classifier backends belong to the Phase A3 design doc.
*   **Spine B distribution and onboarding docs:** VS Code Marketplace / Open VSX publishing, automated `.vsix` release uploads, `AGENTS.md` shims, and `README.md` rewrite stay in the Spine B distribution brief.
*   **Blocking UI model pulls, SSRF vectors, or IDE scraping (`D-0007`):** No synchronous `ollama pull` over MCP stdio, no MCP edits to `ollama_base_url`, no background polling loops hitting Ollama in `status_report()`, and no reading private IDE databases.
*   **New core Python dependencies or breaking MCP legacy test contracts:** Keep the 4 runtime dependencies (`typer`, `httpx`, `pydantic`, `rich`) and keep `status_app.html` free of `<select>`/`<datalist>` tags (`tests/test_mcp_server.py:301`).

--------------------------------------------------------------------------------

## Open Questions

_None remaining. All architectural trade-offs—in-DOM 3-role MCP App chip pickers (`router`, `coder`, `embed_model`; keeping `<select>` out of `status_app.html`), native `<select>` dropdowns in VS Code Webview, `heavy` kept CLI/TOML-only, normalized exact-match plus fail-open offline misses in `semantic.py` (no Jaccard fallback), and projecting the 7 frozen legacy `status_report()["roi"]` keys (summing v3 + legacy v2 savings) from one canonical `offload` snapshot—are resolved and locked below._

--------------------------------------------------------------------------------

## Critical User Journeys (CUJs)

### CUJ 1: Subscription-Only Developer Audits Local Work, Hook Injection, and Cloud Gap
*   **Given:** A developer works in Antigravity or VS Code without `ai-wrap serve` or cloud API keys. Phase A1 has recorded 5 verified compression runs saving 8,000 net tokens, 4 Tier 0 runs, 2 Q&A cache hits, and a `last_hook.json` startup injection.
*   **When:** The developer runs `ai-wrap status --json` or opens the MCP App / VS Code Dashboard (while Ollama is stopped).
*   **Then:** `status_report()` performs zero network requests; the UI renders `This Repo · All-Time` (`Tokens Kept Out of Cloud`, `Local Checks Run`, `Q&A Cache Hits`, and secondary `Local model compute: ... (on-device, $0)`), shows `All Repos · 24h`: `Not tracked (IDE subscription)`, shows `Startup hook: claude (1,482 chars · 2m ago)`, keeps `Proxy Routing Preset` collapsed inside `<details>`, and shows a compact VS Code status bar without `"0% offload"`. Legacy `report["roi"]` keys remain populated and numeric for any older extension install.

### CUJ 2: Developer Switches Embedding Model Safely and Prunes Stale Cache
*   **Given:** `.ai-context/local/semantic_cache.db` contains v1 entries embedded with `nomic-embed-text` and `all-minilm` (both originally embedded using hardcoded v1 Nomic prefixes).
*   **When:** Phase A2 opens `semantic_cache.db`, runs the idempotent v1 -> v2 migration, and the developer switches `embed_model` to `mxbai-embed-large` via `ai-wrap models set --embed mxbai-embed-large` (or clicks `"Scan Installed Models"` -> `"Save Models"` in the UI).
*   **Then:** Migration stamps v1 Nomic rows `'nomic'` and non-Nomic v1 rows `'legacy_nomic'`, preserving non-corrupted partitioning. Switching to `mxbai-embed-large` embeds new entries with the `mxbai` query/document prefix scheme, displays `cache_partition_changed` + `cache_notice` pointing out the new partition, keeps old partitions intact unless cleared, and lets the user prune old commits deterministically via automatic 14-day/500-row limits or `ai-wrap cache clear --stale`.

### CUJ 3: Developer Looks Up Q&A While Ollama Is Offline
*   **Given:** Ollama is stopped on a laptop with an existing `semantic_cache.db` at current `HEAD`.
*   **When:** An agent calls MCP `cache_lookup` (or `ai-wrap cache lookup`) for (a) a trailing-punctuation/case variant of a cached question (`"How do we run pytest?"` vs. `"how do we run pytest"`) and (b) a distinct operator or rephrased non-exact question (`"!flag"` vs. `"flag"`, or `"why does caching skip misses"`).
*   **Then:** Case (a) returns an offline `exact` hit (`score=1.0`, `match_type="exact"`) without calling Ollama. Case (b) catches `OllamaError` safely and returns a cache miss (`{"hit": false}`) without crashing or confusing negated/code identifiers.

### CUJ 4: Developer Uses `Send Handoff to Chat` and `Switch IDE` Without Accidental Actions
*   **Given:** A developer opens the Antigravity MCP App or VS Code Webview and has a subscription chip active in the cooldown card.
*   **When:** The developer clicks `Send handoff to chat` in MCP App or `Sync Shims & Copy Resume Brief` in either UI.
*   **Then:** Clicking `Send handoff to chat` opens an inline in-DOM preview drawer showing the exact handoff text, estimated token count, and fresh-hook warning (zero `window.confirm()`, zero immediate message sent until `Post to Chat` is clicked). Clicking `Sync Shims & Copy Resume Brief` refreshes IDE shims and copies the brief without calling `cooldown_provider`; rate-limit cooldowns require clicking the separate `Mark Rate-Limited Tool` control explicitly.

### CUJ 5: Concurrent Repo-Pinned Model Switch Leaves Machine Global Default Intact While Updating Live Proxy
*   **Given:** Global `default_profile = "6gb"`, the current repo pins `profile = "12gb"` in `.ai-context/config.toml`, `ai-wrap serve` is running, and two processes update `~/.ai-wrap/config.toml` concurrently.
*   **When:** The user switches `coder` on `"12gb"` via VS Code Webview (`ai-wrap models set --coder qwen2.5-coder:latest --json`) or MCP App (`app_set_models`), while a 15-second VS Code poll fires mid-edit.
*   **Then:** `.config.lock` serializes writes with zero deadlock or TOML corruption; global `default_profile` remains `"6gb"`; dirty picker drafts survive the background status tick; and the next `/api/status` call detects the `config.toml` mtime change and displays the updated `"12gb"` `coder` model without restarting the proxy.

### CUJ 6: Malicious / Invalid Model Arguments Rejected Server-Side
*   **Given:** An untrusted prompt induces an MCP client to call `app_set_models` directly with `{"ollama_base_url": "http://169.254.169.254", "router": "llama3.2:latest"}`, `{"heavy": "qwen2.5-coder:32b"}`, `{"profile": "bad.name\n[evil]"}`, or `{"router": "nomic-embed-text:latest"}`.
*   **When:** `McpServer` dispatches the call to `_app_set_models()`.
*   **Then:** Python-side validation rejects the unknown/forbidden key (`ollama_base_url`, `heavy`), non-string value, invalid profile identifier, and embedding-for-chat role mismatch with `ValueError` / `isError: true`, leaving `~/.ai-wrap/config.toml` untouched.

--------------------------------------------------------------------------------

## Technical Plan (Architecture)

### Locked Architectural Decisions

1.  **Single-pass telemetry projection & shared local classifier (`config.py`, `telemetry/db.py`, `telemetry/usage.py`, `status.py`):** Extract `is_local_adapter(adapter: str) -> bool` and `local_provider_names(cfg: GlobalConfig) -> set[str]` in `config.py`. Query each repo's `request_log`, `compression_runs`, and `savings_daily` in one shared helper (`collect_repo_metrics()` in `telemetry/db.py`) reused by `roi_summary()` and `status_report()`, fix `record_run()`'s `savings_daily.compression_tokens` credit (`net_tokens_saved` when `raw_est_tokens > 0` else `prompt_tokens + eval_tokens`), emit `report["offload"]` as the primary contract, and project all 7 frozen `report["roi"]` keys from that canonical snapshot (`roi["compression_tokens"] = compression_net_tokens_saved + compression_legacy_tokens`; `roi["est_cost_saved_usd"] = round((tokens_kept_out_of_cloud + compression_legacy_tokens) / 1_000_000 * cost_per_mtok, 4)`). Local/`ollama` providers never insert into `quota_events` (`record_request(..., local_providers=...)`), are excluded from `usage_report()`, `_subscription_windows()`, `_provider_1h_windows()`, and `detect_runaway_loops()`, and return `0.0` in `usage_ratio(root, provider, cfg: ProviderConfig)`.
2.  **Zero-network `status_report()` with mtime-aware proxy config reload (`config.py`, `status.py`, `compress/service.py`, `proxy/app.py`, `cli.py`):** `status_report(root, cfg=None, *, profile_override=None)` executes zero network or subprocess calls, uses `config.resolve_ollama_url(cfg)` defined in Stage 1, skips `window_usage()` lookups on local adapters, and calls fail-open `resolve_active_profile()` in `compress/service.py` catching `ConfigError` from `.ai-context/config.toml` and reading `.ai-context/local/last_hook.json`. In `proxy/app.py`, `create_app(..., profile_override: str | None = None)` validates and applies `cfg.default_profile = profile_override` before `build_adapters(cfg)`; `_register_dashboard_routes()` tracks `last_stat: tuple[int, int] | None` (`(st.st_mtime_ns, st.st_size)` initialized at startup) ONLY when `watch_config = (global_cfg is None)` under a `threading.Lock()`, validates `new_coder = disk_cfg.profile(profile_override or disk_cfg.default_profile).coder` inside `try ... except (OSError, ConfigError)` before mutating shared `cfg` + `adapter_map["local"].model` in place (advancing `last_stat` only after success), and preserves test-injected `providers`.
3.  **Accurate v1 -> v2 semantic cache backfill & clean offline fail-open (`compress/ollama_client.py`, `cache/semantic.py`):** Define `canonical_ollama_tag()` in leaf `compress/ollama_client.py` (guarded with `if last and ...`). Reuse shared `@contextmanager open_sqlite(..., initialized=...)` from `telemetry/db.py` in `cache/semantic.py:_connect_cache()` (preserving `_INITIALIZED_DBS` test monkeypatches). Inside `file_lock` + `BEGIN IMMEDIATE`, `_migrate_cache_schema()` adds `prefix_scheme TEXT NOT NULL DEFAULT ''` if missing and stamps `'nomic'` when `prefix_scheme_for_model(model) == 'nomic'` else `'legacy_nomic'` (skipping any redundant 5-column index since tables stay `<= 500` rows under `idx_qa_cache_ns_sha`). `lookup_qa()` runs a lightweight metadata query (no `embedding` BLOBs) checking `_normalize_question()` (leading/trailing sentence-punctuation stripping only) in `ORDER BY id DESC`; only on exact miss + reachable Ollama does it fetch partitioned `embedding` BLOBs. Offline `OllamaError` fails open to `None`.
4.  **Non-reentrant-safe global config locking & validation (`config.py`):** Extract internal unlocked `_write_global_config_unlocked()` so `write_global_config()`, `set_global_preset()`, and `save_profile_selection()` never re-enter `file_lock()`. Guard `_global_config_lock()` with `_GLOBAL_CFG_THREAD_LOCK`, replace blocking `msvcrt.LK_LOCK` with bounded `LK_NBLCK` retries on Windows, forbid `.` / leading `-` / control chars, validate `ollama_base_url` via `urlparse`, omit `default_profile in profiles` from `_write_validated_global_toml()` (so existing partial TOMLs keep passing `test_config.py`), enforce profile existence only in `save_profile_selection(..., set_default=True)` and `switch_profile_models()`, materialize **all** `default_profiles()` via `model_dump(exclude_none=True)` whenever `[profiles]` is absent from TOML before patching, and enforce Python key/type allowlists (`router`, `coder`, `embed_model` only; `heavy` CLI/TOML-only) in MCP `_app_set_models()`.
5.  **Fast on-demand 3-role probing without GPU subprocesses (`config.py`, `system/models.py`, `system/probe.py`, `system/recommender.py`, `system/wizard.py`):** `probe_local_models()` skips `detect_gpus()` / PowerShell subprocesses, shares `config.resolve_ollama_url(cfg, env=None)` (mapping `0.0.0.0`, `::`, `[::]`, empty host -> `localhost` + default `11434` on scheme-less hosts + `urlparse`), uses `OllamaClient.list_models()` / `ensure_model()` / `loaded_models()` with 2-second timeouts and hardened `(httpx.HTTPError, ValueError, TypeError)` checks, exposes public `recommender.catalog_suggestions(role)`, and limits interactive UI pickers and MCP `app_set_models` to `router`, `coder`, and `embed_model`.
6.  **Surface-appropriate UI pickers, client state isolation & nonced Proxy CSP (`ui/mcp-app/`, `extensions/vscode/`, `proxy/app.py`, `proxy/dashboard.py`):** Use in-DOM clickable chip pickers in `ui/mcp-app` (zero `<select>` / `<datalist>` in `status_app.html`, keeping `tests/test_mcp_server.py:301` intact) and native `<select>` dropdowns in VS Code `dashboard.ts`; preserve `modelsInventory`, unsaved drafts, action/poll `busy` state (`busyActionToken` / `source`), and `<details id="preset-details">` user toggles across 15-second background polls; emit `Cache-Control: no-store` plus per-request nonced HTTP `Content-Security-Policy` headers (`script-src 'nonce-...'`, `frame-ancestors 'none'`) in `proxy/app.py:dashboard()`; separate `Switch IDE` from `Mark Rate-Limited Tool`; and copy text via host IPC (`copyText`) or off-screen `<textarea>`.

### End-to-End Architecture & Data Flow

```mermaid
flowchart TD
    subgraph ZeroNet["0-Network Fast Path (status_report)"]
        LDB[".ai-context/local/telemetry.db (v3)"] --> SNAP["collect_repo_metrics() (1 SQLite pass)"]
        SNAP --> SR["status_report() [0 network calls]"]
        GDB["~/.ai-wrap/telemetry.db (cloud quota_events)"] --> UR["usage_report() [excludes local & ollama]"] --> SR
        CFG["~/.ai-wrap/config.toml (.config.lock)"] --> SR
        HOOK[".ai-context/local/last_hook.json (A1)"] --> SR
        SR --> JSON["Additive JSON: roi (projected) + offload + models + handoff.hook_receipt + proxy"]
    end

    subgraph OnDemand["On-Demand Model Control (2s fail-open)"]
        UI["UI Scan Action / ai-wrap models"] --> PROBE["probe_local_models() [no detect_gpus]"]
        PROBE -->|"GET /api/tags then /api/ps (2s)"| OLL["Local Ollama"]
        SWITCH["switch_profile_models() [set_default=False]"] -->|"thread + file_lock(.config.lock)"| CFG
        SWITCH -->|"embed changed?"| CNOTE["Warn: cache_partition_changed"]
    end

    subgraph CacheV2["Partitioned Semantic Cache (semantic_cache.db v2)"]
        CFG -.->|"active (embed_model, prefix_scheme)"| LOOK["lookup_qa() [ORDER BY id DESC]"]
        SWITCH -.->|"partition check"| CSTAT["cache_stats()"]
        LOOK --> EXACT{"Exact normalized Q (no BLOB load)?"}
        EXACT -->|yes| HIT["Return CacheMatch (hits = hits + 1)"]
        EXACT -->|no| EMB["Ollama /api/embed (prefix_scheme)"]
        EMB -->|ok| COS["Partitioned Cosine (ns, head_sha, model, dim, prefix_scheme)"]
        COS -->|">= threshold"| HIT
        COS -->|"< threshold"| MISS["Return None"]
        EMB -->|OllamaError| MISS
        HIT -->|"record_cache_hit() if SESSION_STATE.json"| LDB
    end

    JSON --> MCPUI["MCP App (ui/mcp-app -> status_app.html)"]
    JSON --> VSC["VS Code Extension + Webview"]
    JSON --> DASH["Proxy Dashboard (/api/status mtime reload + nonced CSP)"]
    MCPUI -->|"app_probe_models"| PROBE
    MCPUI -->|"app_set_models (3 roles, installed only)"| SWITCH
    VSC -->|"probeModels (CLI --json)"| PROBE
    VSC -->|"setModels (CLI --json)"| SWITCH
```

### Component Architecture & Contracts

#### 1. Scope-Separated Telemetry & Zero-Network `status_report()` (`config.py`, `telemetry/db.py`, `telemetry/usage.py`, `compress/service.py`, `status.py`, `proxy/app.py`, `cli.py`, `mcp/tools.py`)

*   **Shared local-adapter classifier & Ollama URL resolver (`src/aiorch/config.py`):**
    *   Add `is_local_adapter(adapter: str) -> bool` returning `adapter == "ollama"` (single Phase A3 swap point for OpenAI-compatible local adapters) and `local_provider_names(cfg: GlobalConfig) -> set[str]` returning `{"local"} | {name for name, p in cfg.providers.items() if is_local_adapter(p.adapter)}`. Reuse `is_local_adapter()` / `local_provider_names()` across `telemetry/db.py`, `telemetry/usage.py` (including `usage.py:77` `estimate_cost_usd`), `status.py`, and `proxy/engine.py:325`.
    *   Define `resolve_ollama_url(cfg: GlobalConfig | None = None, env: Mapping[str, str] | None = None) -> str` in `config.py` (during Stage 1 so `compress/service.py`, `status.py`, `system/probe.py`, and `system/models.py` share one helper), preserving `probe.py:407` precedence: consult `OLLAMA_HOST` from `env` (or `os.environ`) **only** when `cfg is None` or `cfg.ollama.base_url.rstrip("/") == "http://localhost:11434"`, otherwise honor explicit `cfg.ollama.base_url` (protecting `scripts/e2e_lifecycle.py:650`'s `127.0.0.1:1` offline override and explicit LAN/Tailscale configs). Apply bare unbracketed IPv6 (`::`) and scheme/port normalization (`http://` + `:11434` ONLY when no port is present on a scheme-less host—explicit-scheme URLs such as `https://ollama.example.com` do not get `:11434` appended), wildcard mapping (`0.0.0.0`, `::`, `[::]`, empty host -> `localhost`), and `urlparse` validation (`http`/`https`, non-empty `netloc`, zero whitespace/control chars) to the selected candidate, failing open to `"http://localhost:11434"` if malformed.
*   **Isolate local traffic & align `savings_daily` (`src/aiorch/telemetry/db.py`):**
    *   Extract shared `@contextmanager def open_sqlite(db_file: Path, init_locked: Callable[[sqlite3.Connection], None], *, initialized: set[Path], lock_path: Path | None = None, thread_lock: threading.Lock | None = None, timeout: float = 10.0) -> Iterator[sqlite3.Connection]:` so `telemetry/db.py` passes `_INITIALIZED_DBS` (preserving `tests/test_telemetry.py:172, 238` monkeypatches) and `cache/semantic.py` passes `_INITIALIZED_CACHE_DBS`, while keeping `PRAGMA journal_mode=WAL;` gated on `cur_ver < target_ver` inside `init_locked` before `BEGIN IMMEDIATE`. Both modules share one SQLite opener.
    *   Extract shared `collect_repo_metrics(root: Path, local_providers: set[str]) -> dict[str, int | float | None]`: returns zeroed metrics without opening SQLite when `not db_path(root).exists()`; otherwise executes ONE `with connect(root) as conn:` pass querying:
        *   `request_log WHERE status = 200`: `local_proxy_tokens`, `cloud_proxy_tokens` (`total - local`).
        *   `compression_runs WHERE status = 'ok'`: `compression_runs` (`COUNT(*)`), `compression_net_tokens_saved` (`COALESCE(SUM(CASE WHEN raw_est_tokens > 0 THEN net_tokens_saved ELSE 0 END), 0)`), `compression_legacy_tokens` (`COALESCE(SUM(CASE WHEN raw_est_tokens = 0 THEN prompt_tokens + eval_tokens ELSE 0 END), 0)`), `compression_local_compute_tokens` (`COALESCE(SUM(prompt_tokens + eval_tokens), 0)`).
        *   `savings_daily`: `cache_hits`, `cache_tokens_saved`, `tier0_runs`.
    *   Update `roi_summary()` (`db.py:368-383`) to call `collect_repo_metrics()` so `roi_summary()` stays identical to `status.py`.
    *   In `record_run()` (`db.py:341`), credit `savings_daily.compression_tokens` with `metrics.net_tokens_saved if metrics.raw_est_tokens > 0 else (metrics.prompt_tokens + metrics.eval_tokens)` (preserving legacy v2 test behavior where `raw_est_tokens == 0` while keeping new v3 rows accurate).
    *   In `record_request(..., local_providers: set[str] | None = None)` (`db.py:407-472`): resolve `local_flag = bool(is_local)` when `is_local is not None`; when `is_local is None` and `status == 200`, check `provider in local_providers` if supplied else resolve `local_provider_names(load_global_config())` catching `ConfigError` -> `{"local"}` (noting `proxy/engine.py:325` already passes `is_local` explicitly on HTTP 200). Write to global `quota_events` only when `status == 200 and not local_flag` (repo `request_log` still records local proxy requests for `local_proxy_tokens`).
    *   In `usage_ratio(root: Path, provider: str, cfg: ProviderConfig) -> float` (`db.py:491-499`), check `if provider == "local" or is_local_adapter(cfg.adapter): return 0.0` directly on the `ProviderConfig` argument `cfg` before calling `window_usage()`.
*   **Filter local/`ollama` rows from cloud usage reports (`src/aiorch/telemetry/usage.py`):**
    *   Add `_local_provider_filter(cfg: GlobalConfig) -> tuple[str, list[object]]` building sorted `excluded = sorted(local_provider_names(cfg))` SQL placeholders (`provider NOT IN (...)`).
    *   Preserve the exact keyword-only signature on `detect_runaway_loops(*, window_minutes: int = 5, req_threshold: int = 30, token_threshold: int = 150_000, cfg: GlobalConfig | None = None) -> list[dict]` (`usage.py:219-224`, preserving `tests/test_usage_monitor.py:105`). Apply `_local_provider_filter(cfg or load_global_config())` to `detect_runaway_loops()`, `usage_report()` (`totals`, `breakdown`, and new `sources` query `SELECT DISTINCT COALESCE(NULLIF(source, ''), 'proxy') ...`), and `_subscription_windows()` (`usage.py:301-363`, passing `cfg` from `usage.py:432` and wrapping `((subscription = ? OR provider IN (...)) AND provider NOT IN (...))` in parentheses). Forward `cfg=active_cfg` at `usage.py:459`. Include `"sources": []` in `usage_report()`'s early return when `not global_db_path().exists()` (`usage.py:399-408`), and skip `is_local_adapter(p.adapter)` inside `_provider_1h_windows()`.
*   **Fail-open active profile & URL resolver (`src/aiorch/compress/service.py`, `src/aiorch/status.py`):**
    *   Add fail-open `resolve_active_profile(root: Path, *, global_cfg: GlobalConfig | None = None, profile_override: str | None = None) -> tuple[str, ModelProfile, Literal["repo", "global"]]` in `service.py` (existing `active_profile()` raises on invalid repo TOML): catches `ConfigError` on `load_repo_config(root)` or unknown `profile_override`/`repo_cfg.profile`, falling back to `(cfg.default_profile, cfg.profile(), "global")`.
    *   Update `status_report(root: Path, cfg: GlobalConfig | None = None, *, profile_override: str | None = None) -> dict` (`status.py:104`), forwarding `profile_override` into `resolve_active_profile(root, global_cfg=cfg, profile_override=profile_override)`. Set `providers["local"]["model"] = profile.coder` (`status.py:120`), skip `window_usage()` and `usage_ratio()` calls for providers where `is_local_adapter(p.adapter)` (emitting exact existing keys `"usage_ratio": 0.0` and `"window": {"requests": 0, "tokens": 0}`), read `.ai-context/local/last_hook.json` fail-open via `_read_hook_receipt(root)`, emit `report["proxy"] = {"has_cloud_providers": any(not is_local_adapter(p.adapter) for p in cfg.providers.values())}`, extend `recent_activity()` with `mode, fidelity_status, raw_est_tokens, emitted_est_tokens, net_tokens_saved`, and keep all helper functions under `C90 <= 10`.
    *   Emit `report["offload"]` from rendered fields only:
        ```json
        {
          "repo": {
            "tokens_kept_out_of_cloud": 12450,
            "compression_runs": 7,
            "compression_net_tokens_saved": 11200,
            "compression_local_compute_tokens": 1840,
            "tier0_runs": 9,
            "cache_hits": 3,
            "cache_tokens_saved": 1250,
            "local_proxy_tokens": 0,
            "cloud_proxy_tokens": 0,
            "proxy_offload_ratio": null
          },
          "global": {
            "cloud_tracked": false,
            "cloud_24h_tokens": 0,
            "cloud_24h_requests": 0,
            "cloud_24h_cost_usd": 0.0,
            "cloud_sources": []
          }
        }
        ```
        Where `tokens_kept_out_of_cloud = compression_net_tokens_saved + cache_tokens_saved + local_proxy_tokens`, `proxy_offload_ratio = round(local / total, 3) if total > 0 else None`, and `cloud_tracked = (totals["requests"] > 0 or totals["total_tokens"] > 0 or totals["est_cost_usd"] > 0)`.
    *   **Legacy `roi` projection (`roi_metrics()`):** Project all 7 frozen keys (`local_tokens`, `cloud_tokens`, `offload_ratio = proxy_offload_ratio or 0.0`, `compression_tokens = compression_net_tokens_saved + compression_legacy_tokens`, `cache_hits`, `cache_tokens_saved`, `est_cost_saved_usd = round((tokens_kept_out_of_cloud + compression_legacy_tokens) / 1_000_000 * cost_per_mtok, 4)`), matching `roi_summary()` and mixed v2/v3 telemetry tests.
    *   Emit `report["models"]` (0-network, using unified `resolve_ollama_url(cfg)`):
        ```json
        {
          "active_profile": "6gb",
          "profile_source": "global",
          "router": "llama3.2:latest",
          "coder": "qwen2.5-coder:1.5b",
          "heavy": "qwen2.5-coder:latest",
          "embed_model": "nomic-embed-text",
          "ollama_base_url": "http://localhost:11434",
          "cache_partition": {"model": "nomic-embed-text:latest", "prefix_scheme": "nomic"}
        }
        ```
*   **Mtime-aware proxy config reload & agent text fix (`proxy/app.py`, `cli.py`, `mcp/tools.py`):**
    *   In `proxy/app.py`: add `profile_override: str | None = None` to `create_app()`; if `profile_override is not None`, validate `cfg.profile(profile_override)` and set `cfg.default_profile = profile_override` **before** `build_adapters(cfg)` (`proxy/app.py:268`). Initialize `last_stat: tuple[int, int] | None` as `(st.st_mtime_ns, st.st_size)` from `global_config_path().stat()` at startup (`None` if absent). In `cli.py:serve()` (`cli.py:486-504`), pass `profile_override=profile` with `global_cfg=None`. Set `watch_config = (global_cfg is None)`. Extend `_register_dashboard_routes(app, root, cfg, *, adapter_map, watch_config, profile_override, last_stat)` (`proxy/app.py:230, 297`): inside `/api/status`, under a closure `threading.Lock()`, if `watch_config` sees a changed `(st.st_mtime_ns, st.st_size)` inside `try ... except (OSError, ConfigError)`, load `disk_cfg = load_global_config()` and resolve `target = profile_override or disk_cfg.default_profile` plus `new_coder = disk_cfg.profile(target).coder` **before** mutating shared `cfg` (`cfg.profiles = disk_cfg.profiles`, `cfg.ollama = disk_cfg.ollama`, `cfg.routing.preset = disk_cfg.routing.preset`, and `cfg.default_profile = disk_cfg.default_profile` only if `profile_override is None`), updating `adapter_map["local"].model = new_coder` if `"local"` is in `adapter_map`, and advancing `last_stat` only after success (preserving test-injected `providers` from `create_app(..., global_cfg=_cfg())`). Call `status_report(root, cfg, profile_override=profile_override)`.
    *   In `mcp/tools.py:_status_tool_result()` (`L264-283`), keep `ai-wrap v{version} | preset={preset}` (`tests/test_mcp_server.py:314`) and replace `offload={pct}% | saved=${saved}` with `kept_local={tokens:,}t | cloud={cloud_status}` computed from `report["offload"]`, where `cloud_status = "not_tracked"` when `cloud_tracked=False`, else `f"{cloud_24h_tokens:,}t (${cloud_24h_cost_usd:.4f})"`.

#### 2. Model-Partitioned Semantic Cache v2 & Offline Exact Match (`src/aiorch/compress/ollama_client.py`, `src/aiorch/cache/semantic.py`)

*   **Tag canonicalization & prompt prefix table:**
    *   Define `canonical_ollama_tag(model: str) -> str` in leaf module `src/aiorch/compress/ollama_client.py` (zero internal `aiorch.*` imports; prevents import cycles): strips whitespace; returns `""` if empty; inspects `last = clean.rsplit("/", 1)[-1]`; appends `":latest"` **only if** `last and ":" not in last and "@" not in last and not last.lower().endswith(".gguf")` (handling `localhost:5000/model`, `hf.co/org/model`, `@sha256:...`, trailing slashes, and future Phase A3 `.gguf` filenames). Reused in `ollama_client.py:ensure_model()` (`L131`), `recommender.py`, `wizard.py`, `status.py`, `system/models.py`, and `semantic.py`.
    *   In `semantic.py`: `prefix_scheme_for_model(model: str) -> str` returns `"nomic"` (`"nomic-embed"` in lower tag), `"mxbai"` (`"mxbai-embed"`), `"e5"` (`"e5-"` or `"/e5"`), else `"none"`. `format_embed_input(text: str, *, model: str, is_query: bool) -> str` prepends `("search_query: ", "search_document: ")` for `"nomic"`, `("Represent this sentence for searching relevant passages: ", "")` for `"mxbai"`, `("query: ", "passage: ")` for `"e5"`, and `("", "")` for `"none"`.
*   **Atomic Schema v2 Migration (`CACHE_SCHEMA_VERSION = 2`):**
    *   `_CACHE_DDL_STATEMENTS` creates `qa_cache` (with `prefix_scheme TEXT NOT NULL DEFAULT ''` for new databases) and `idx_qa_cache_ns_sha` ONLY (no redundant 5-column partition index on `<= 500`-row tables already narrowed by `idx_qa_cache_ns_sha`).
    *   `_connect_cache(root)` delegates to `telemetry.db.open_sqlite(resolved, _init_cache_locked, initialized=_INITIALIZED_CACHE_DBS, lock_path=resolved.with_suffix(".lock"))`: inside `init_locked`, if `cur_ver < 2`, runs `PRAGMA journal_mode=WAL;` then `BEGIN IMMEDIATE`, runs `_CACHE_DDL_STATEMENTS`, and runs `_migrate_cache_schema(conn)`:
        1. Reads `PRAGMA table_info(qa_cache)`; if `"prefix_scheme"` is missing on a v1 DB, runs `ALTER TABLE qa_cache ADD COLUMN prefix_scheme TEXT NOT NULL DEFAULT ''`.
        2. Selects rows `WHERE prefix_scheme = ''` in Python and updates each row with `canonical_ollama_tag(row["model"])` and `prefix_scheme = 'nomic'` if `prefix_scheme_for_model(row["model"]) == 'nomic'` else `'legacy_nomic'`.
        3. Sets `PRAGMA user_version = 2;`.
*   **Partitioned Lookup & Fail-Open Offline Exact Match (`lookup_qa`, `store_qa`, `clear_cache`, `cache_stats`):**
    *   `CacheMatch`: add defaults `match_type: Literal["exact", "semantic"] = "semantic"` and `model: str = ""`.
    *   `_normalize_question(text: str) -> str`: folds case, collapses internal whitespace (`" ".join(text.lower().split())`), and strips trailing sentence punctuation (`re.sub(r"[\s?!.,;:]+$", "", collapsed)` with fallback to `collapsed` if stripped empty), preserving code operators such as `"!flag"` vs. `"flag"` and `"C++"` vs. `"C#"`.
    *   `_record_and_return_match(...)`: executes `UPDATE qa_cache SET hits = hits + 1 WHERE id = ? RETURNING hits`; if `fetchone()` is `None` (concurrent deletion/pruning race), handles safely by preserving `hits` without crashing; calls `record_cache_hit()` ONLY when `(context_dir(root) / "SESSION_STATE.json").is_file()`.
    *   `lookup_qa()` resolution order:
        1. **Pass 1 (lightweight exact metadata query):** `SELECT id, question, answer, model, dim, prefix_scheme, tokens_est, hits FROM qa_cache WHERE namespace = ? AND head_sha = ? ORDER BY id DESC` (zero `embedding` BLOB reads!). If `_normalize_question(row["question"]) == q_norm`, return `_record_and_return_match(..., match_type="exact")`.
        2. **Pass 2 (partitioned semantic lookup):** Resolve `canon_model = canonical_ollama_tag(profile.embed_model)` and `scheme = prefix_scheme_for_model(canon_model)`. Wrap `_embed_text(root, format_embed_input(q_clean, model=canon_model, is_query=True), model=canon_model, client=client)` in `try ... except OllamaError: return None` (after updating `OllamaClient.embed()` to wrap `httpx.HTTPError`, `ValueError`, and `TypeError` as `OllamaError`). Fail open on offline Ollama with zero Jaccard heuristic matching.
        3. Fetch vectors strictly matching `(namespace, head_sha, canon_model, len(q_vec), scheme)` `ORDER BY id DESC`, score via `_cosine()`, return best match `>= threshold` (`match_type="semantic"`).
    *   `store_qa()`: keep existing `cache_db_path(root)` behavior so standalone temp-dir unit tests work unchanged while keeping `record_cache_hit()` gated on `(context_dir(root) / "SESSION_STATE.json").is_file()`; embed with `format_embed_input(..., is_query=False)`; store `canon_model` + `scheme`; prune stale `head_sha != ?` older than 14 days when `sha != ""`; and enforce `max_keep_rows = 500` via `DELETE FROM qa_cache WHERE id NOT IN (SELECT id FROM qa_cache ORDER BY id DESC LIMIT ?)` in all repos (including non-git `sha == ""`).
    *   `clear_cache(root, *, namespace=None, stale_only=False, model=None) -> int`: if `stale_only and not sha: return 0`; normalize `model` with `canonical_ollama_tag(model)` before filtering; AND-compose active predicates.
    *   `cache_stats(root)`: return consistent additive keys whether DB exists or not: `entries`, `total_hits`, `current_head_sha`, `active_model`, `prefix_scheme`, `active_partition_entries`, `stale_entries` (`0` when `current_head_sha == ""`), `partitions: list[dict[str, object]]` (`[{"model", "dim", "prefix_scheme", "entries", "hits"}]`), and preserve `"Entries: <N>"` line format in `ai-wrap cache stats` (`tests/test_cli.py:175`).

#### 3. Locked Global Config Writes & Identifier Hardening (`src/aiorch/config.py`)

*   `_PROFILE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")` (blocks `.` nested-table injection and leading `-`).
*   `_MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/@-]{0,127}$")` (blocks leading `-` CLI flag injection).
*   `_format_toml_value(value: object)`: raise `ConfigError` on `None`, non-finite `float` (`math.isnan`/`math.isinf`), or strings containing `\n`, `\r`, `\x7f`, or control characters (`ord(c) < 0x20`).
*   `file_lock(lock_path)`: keep POSIX `fcntl.flock` and upgrade Windows branch from `msvcrt.LK_LOCK` (1s stalls, 10s crash) to bounded `msvcrt.LK_NBLCK` retries (`0.005s` to `0.02s` backoff up to `10s`, raising `TimeoutError` if exceeded).
*   `_global_config_lock()`: acquires in-process `_GLOBAL_CFG_THREAD_LOCK` then `file_lock(global_home() / ".config.lock")`.
*   **Deadlock prevention & partial TOML compatibility:** Extract unlocked `_write_global_config_unlocked(*, overwrite: bool = False) -> tuple[Path, bool]`. Only public entrypoints `write_global_config()`, `set_global_preset()`, and `save_profile_selection()` acquire `_global_config_lock()`. Do **not** reject `default_profile not in cfg.profiles` inside `_write_validated_global_toml()`, because partial existing TOMLs (`tests/test_config.py:17-35`) rely on `GlobalConfig` built-in defaults for omitted profiles during preset updates. Enforce `clean_name in global_cfg.profiles` on `save_profile_selection(..., set_default=True)` and `switch_profile_models()`.
*   Whenever `"profiles"` is absent from `tomllib.loads(text)` inside `save_profile_selection(profile_name, ...)` (for **both** `set_default=False` and `set_default=True`, covering minimal TOMLs such as `scripts/e2e_lifecycle.py:650`), materialize **all** built-in `default_profiles()` sections using `model.model_dump(exclude_none=True)` before patching `[profiles.<clean_name>]` with `updates`. This preserves sibling profiles (`cpu`, `6gb`, `12gb`, `24gb`), preserves unpatched hardware fields (`embed_num_gpu = 0`, `max_loaded_models = 2`), and avoids passing `None` into `_format_toml_value()`. Validate each non-`None` role value against `_MODEL_NAME_RE`, validate `ollama_base_url` via `urlparse` (`http`/`https`, non-empty `netloc`, zero whitespace/control chars), and patch top-level `default_profile` only when `set_default=True`.

#### 4. On-Demand Model Discovery, CLI & MCP Control Tools (`system/models.py`, `probe.py`, `recommender.py`, `wizard.py`, `ollama_client.py`, `service.py`, `cli_monitors.py`, `cli.py`, `mcp/tools.py`)

*   **Shared plumbing & client hardening:**
    *   In `compress/ollama_client.py`: wrap `(httpx.HTTPError, ValueError, TypeError)` across `list_models()`, `loaded_models()`, and `embed()`, validate response dict/list shapes and finite non-empty float vectors, and use `canonical_ollama_tag()` inside `ensure_model()` (`L131`).
    *   In `system/probe.py`: keep `_resolve_ollama_url(cfg: GlobalConfig | None = None, env: Mapping[str, str] | None = None) -> str` delegating to `config.resolve_ollama_url(cfg, env)` (so Stage 1 `status.py` and `compress/service.py` call `config.resolve_ollama_url()` directly with zero Stage 2 import dependency).
    *   In `system/recommender.py` & `system/wizard.py`: reuse `canonical_ollama_tag()`, and add `recommender.catalog_suggestions(role: Literal["router", "coder", "embed", "embed_model"]) -> list[dict[str, object]]` mapping `"embed_model"` -> `"embed"` on `_BUILTIN_CATALOG` tuples `(tag, size_gb, base_quality_score, note)` and returning exact fields:
        ```json
        [{"tag": "llama3.2:latest", "est_size_gb": 2.0, "score": 90.0, "note": "..."}]
        ```
*   **New module `src/aiorch/system/models.py` (`D5`-safe):**
    *   `_EMBED_HINTS = ("embed", "minilm", "bge", "e5-")`. `is_embed_model(tag: str) -> bool` checks substring membership in `tag.lower()`.
    *   `probe_local_models(root: Path, *, check_ollama: bool = True, client: OllamaClient | None = None) -> dict[str, object]`:
        *   Zero `detect_gpus()` / PowerShell subprocesses. Uses fail-open `service.resolve_active_profile(root)` + `config.resolve_ollama_url(global_cfg)`.
        *   If `check_ollama`: opens `OllamaClient(base_url, connect_timeout=min(2.0, cfg.ollama.connect_timeout_s), read_timeout=2.0)` (unless injected `client` supplied). Calls `list_models()`; if `OllamaError`, short-circuits `/api/ps` (`reachable=False, error=str(exc), installed=[], loaded=[]`). On success, calls `loaded_models()` (`except OllamaError: set()`) converting `set[str]` to `sorted(...)`.
        *   Splits tags into `chat_models` vs. `embed_models` (while keeping `installed`), annotates 3-role `suggestions` with `"installed": bool` and `"pull_command": f"ollama pull {tag}"`, and returns:
            ```json
            {
              "active_profile": "6gb",
              "profile_source": "global",
              "ollama_base_url": "http://localhost:11434",
              "reachable": true,
              "error": null,
              "configured": {"router": "llama3.2:latest", "coder": "qwen2.5-coder:1.5b", "heavy": "qwen2.5-coder:latest", "embed_model": "nomic-embed-text"},
              "installed": ["llama3.2:latest", "nomic-embed-text:latest", "qwen2.5-coder:1.5b"],
              "chat_models": ["llama3.2:latest", "qwen2.5-coder:1.5b"],
              "embed_models": ["nomic-embed-text:latest"],
              "loaded": ["llama3.2:latest"],
              "suggestions": {
                "router": [{"tag": "llama3.2:latest", "est_size_gb": 2.0, "score": 90.0, "note": "...", "installed": true, "pull_command": "ollama pull llama3.2:latest"}],
                "coder": [],
                "embed_model": []
              }
            }
            ```
    *   `switch_profile_models(root: Path, *, router: str | None = None, coder: str | None = None, heavy: str | None = None, embed_model: str | None = None, profile_name: str | None = None, verify_installed: bool = True, set_default: bool = False, client: OllamaClient | None = None) -> dict[str, object]`:
        *   Resolves effective repo profile (`effective_profile, _, _ = resolve_active_profile(root, global_cfg=global_cfg)`), targets `target_profile = profile_name or effective_profile`, validates `target_profile in global_cfg.profiles`, requires `>= 1` non-`None` role, validates against `_MODEL_NAME_RE`.
        *   When `verify_installed=True`: calls `list_models()` (2s timeout), compares `canonical_ollama_tag()`, raises `ConfigError(f"Model '{val}' is not installed in Ollama. Run: ollama pull {val}")` if missing, and rejects `is_embed_model(val)` on chat roles (`router`/`coder`/`heavy`).
        *   Computes `cache_partition_changed = (embed_model is not None and target_profile == effective_profile and (canon_new, scheme_new) != (canon_old, scheme_old))` with `cache_notice` citing `cache_stats(root)["active_partition_entries"]`. Persists via `save_profile_selection(target_profile, ..., set_default=set_default)` and returns:
            ```json
            {
              "profile": "6gb",
              "updated": {"coder": "qwen2.5-coder:latest"},
              "models": {"router": "llama3.2:latest", "coder": "qwen2.5-coder:latest", "heavy": "qwen2.5-coder:latest", "embed_model": "nomic-embed-text"},
              "verified_installed": true,
              "cache_partition_changed": false,
              "cache_notice": null
            }
            ```
*   **Boundary parameter mapping (`heavy` CLI/TOML-only):**

| Concept | Python (`config.py` / `models.py`) | `status_report()["models"]` | CLI (`ai-wrap models set`) | MCP (`app_set_models`) |
| :--- | :--- | :--- | :--- | :--- |
| Target profile | `profile_name` | `active_profile` | `--profile` | `profile` |
| Embed role | `embed_model` | `embed_model` | `--embed` | `embed_model` |
| Heavy role | `heavy` | `heavy` (display only) | `--heavy` | Forbidden (`ValueError`) |
| Endpoint | `ollama_base_url` | `ollama_base_url` | `config.toml` / `setup` | Forbidden (`ValueError`) |

*   **CLI & MCP Control Plane (`src/aiorch/cli_monitors.py`, `src/aiorch/cli.py`, `src/aiorch/mcp/tools.py`):**
    *   In `cli_monitors.py`: add `models_app = typer.Typer(no_args_is_help=False)` registered on `app` as `ai-wrap models`. `@models_app.callback(invoke_without_command=True)` checks `if ctx.invoked_subcommand is not None: return`, runs `probe_local_models(resolved, check_ollama=not no_ollama)` for `ai-wrap models [--path ...] [--json] [--no-ollama]`. `@models_app.command("set")` runs `switch_profile_models(..., verify_installed=not force)` for `ai-wrap models set [--path ...] [--profile ...] [--router ...] [--coder ...] [--heavy ...] [--embed ...] [--force] [--json]`. **Both** subcommands catch `ConfigError` (plus `OllamaError` on `set`): when `--json` is set, emit `json.dumps({"ok": False, "error": str(exc)})` to `stdout` and `raise typer.Exit(1)` (never `sys.exit(1)`); when `--json` is false, print to `Console(stderr=True)` and `raise typer.Exit(1)`.
    *   In `mcp/tools.py`, register two `_APP_ONLY_META` tools:
        *   `app_probe_models`: `_with_path_schema(_EMPTY_SCHEMA)` -> `ToolResult(text=..., structured_content={"models_inventory": inventory})`.
        *   `app_set_models`: `_with_path_schema` with optional `"profile"`, `"router"`, `"coder"`, `"embed_model"` **only** (`"heavy"` omitted). Handler checks `unknown = set(args) - {"path", "profile", "router", "coder", "embed_model"}` and rejects non-`str` values (`not isinstance(v, str)`) or unknown keys (`ollama_base_url`, `base_url`, `verify_installed`, `heavy`) with `ValueError`, calls `switch_profile_models(..., verify_installed=True, set_default=False)`, attaches `report["model_switch"] = switch_res`, and returns updated `ToolResult`.

#### 5. Three-Surface UI Clarity & Safety Updates (`ui/mcp-app/`, `extensions/vscode/`, `src/aiorch/proxy/app.py`, `src/aiorch/proxy/dashboard.py`)

All UI surfaces share the `This Repo · All-Time` vs. `All Repos · 24h` taxonomy, zero standalone `"Offload"` labels, legacy `report.roi` fallbacks if `report.offload` is absent, safe DOM updates (`textContent` / `createElement` in TypeScript; `esc()` + per-request nonced HTTP CSP in `proxy/app.py` + `proxy/dashboard.py`), and preservation of scanned `modelsInventory`, unsaved drafts, `state.busy`, and preset drawer state across 15-second polls:

| Surface Card / Control | v0.8.5 Defect | Phase A2 Behavior (Scope Notes Explicit) |
| :--- | :--- | :--- |
| **Savings Card** (All 3 Surfaces) | Mixes repo compression GPU burn (`"Compress tok"`) and global 24h proxy counts under `"ROI & Local Savings"` / `"Offload 100%"` | Two blocks: **`This Repo · All-Time`** (`Tokens Kept Out of Cloud`, `Local Checks Run`, `Q&A Cache Hits`, muted secondary `Local model compute: X tok (on-device, $0)`), and **`All Repos · 24h`** (`Not tracked (IDE subscription)` when `cloud_tracked=false`, else formatted `X tok \| $Y (sources)`). Show `Proxy Local Ratio` only when `proxy_offload_ratio !== null`. |
| **Routing Preset** (MCP App & VS Code) | Shown prominently even without proxy/cloud config | Wrap inside `<details id="preset-details">`. Collapse by default ONLY when `!report.proxy?.has_cloud_providers && local_proxy_tokens === 0 && cloud_proxy_tokens === 0` **AND** proxy is not serving the view (`VS Code source !== "proxy"`; **never** collapsed on `proxy/dashboard.py`). Track `userToggledPreset` so 15s ticks never snap it open/shut. Label: `"Proxy Routing Preset (balanced — inactive when ai-wrap serve is off)"`. |
| **Handoff & Startup Hook Receipt** (All 3) | No visibility into `last_hook.json`; MCP `Send handoff to chat` sends immediately | Read `handoff.hook_receipt?.session_start`: validate `tsMs = Date.parse(ts); Number.isFinite(tsMs)`, render `Startup hook: <format> (<chars> chars · <age>)` (`truncated` tag if true). Freshness: age `< 30m && stale_commits === 0`. **MCP App (`#handoff-drawer`):** `Send handoff to chat` opens inline `<div id="handoff-drawer">` with exact text, `~Math.ceil(text.length / 4) tok`, fresh-hook notice, and `Post to Chat` / `Cancel` buttons (zero `window.confirm()`). |
| **Switch IDE vs. Cooldown** (MCP App & VS Code) | `Sync Shims & Copy Resume Brief` silently cools down active chip | Separate sub-panels: **`Switch IDE`** (`Sync Shims & Copy Resume Brief` -> calls `app_prepare_resume` / `{ type: "prepareResume" }` with zero cooldown args; backend keeps `cooldown_provider` optional for CLI/API compat), and **`Mark Rate-Limited Tool (Cooldown)`** (chips + custom input + duration + `Mark Cooldown` button calling `app_set_cooldown`). |
| **Local Models Picker** (`ui/mcp-app` chips; `dashboard.ts` native `<select>`; `proxy/dashboard.py` read-only) | No model picker; 15s polls overwrite state; `<select>` banned in `status_app.html` | **0-network on load:** display configured `router`, `coder`, `embed_model` (plus `heavy` read-only line if non-default, and `ollama_base_url`). **`Scan Installed Models`** triggers dedicated `probeModels()` (`app_probe_models`) or `{ type: "probeModels" }` -> `ai-wrap models --json`, caching `modelsInventory` outside `currentReport`. Render 3-role **in-DOM chip pickers** in `ui/mcp-app` (zero `<select>`/`<datalist>`) and **native `<select>`** dropdowns in VS Code `dashboard.ts` (no iframe popup clipping in VS Code), plus copyable `ollama pull <tag>` buttons (MCP `tryCopyText()` using off-screen `<textarea>` `position: fixed; left: -9999px; top: 0; opacity: 0;`; VS Code `{ type: "copyText", text }` -> `vscode.env.clipboard.writeText`), and **`Save Models`** -> `app_set_models` / `{ type: "setModels", ... }`. |
| **Recent Compressions** (MCP App & Proxy Dashboard) | Shows `prompt_tokens + eval_tokens` only (`0t` on deterministic runs) | Prefer v3 fields when `raw_est_tokens > 0`: show `mode`, `fidelity_status`, and `{raw} -> {emitted}t (saved {net}t)`, falling back to `prompt_tokens + eval_tokens` when `raw_est_tokens === 0`. |
| **VS Code Status Bar** (`extension.ts`) | `$(pulse) ai-wrap: balanced \| fresh \| 0%` | Render `$(pulse) ai-wrap: <fresh\|stale N\|uninit> \| <fmtTok(kept)> kept local` (`0 -> "0"`, `<1000 -> N`, `>=1000 -> (n/1000).toFixed(1)k`, `>=1M -> (n/1000000).toFixed(1)M`), appending `\| $(clock) N` cooldowns; fallback to `roi.local_tokens + roi.compression_tokens + roi.cache_tokens_saved` when `report.offload` absent. Tooltip uses `This Repo` / `All Repos` headings. |

*   **UI Concurrency, `extractReport` & VS Code IPC (`app.ts`, `extension.ts`, `dashboard.ts`):**
    *   In `ui/mcp-app/src/app.ts`: guard `extractReport()` against null/partial structured results; implement dedicated `probeModels()` and `saveModels()` functions gated by `busyActionToken` so background `app_refresh_status` ticks never overwrite `modelsInventory`, dirty selections, or in-flight `busy` state; disable buttons and chip controls while busy.
    *   In `extensions/vscode/src/extension.ts`: update `execCli` (`L97`) to parse JSON `.error` from `stdout` (if valid JSON with string `"error"`) before falling back to `stderr?.trim() || stdout?.trim() || err.message`; validate `PROFILE_NAME_RE` / `MODEL_NAME_RE`; handle Webview -> Host `DashboardMessage` union (`{ type: "probeModels" }`, `{ type: "setModels", profile?: string, router?: string, coder?: string, embed_model?: string }`, `{ type: "copyText", text: string }`, `{ type: "prepareResume" }`); emit Host -> Webview `{ type: "modelsInventory", payload }`, `{ type: "notice", message: string, error?: boolean, source: "action" | "poll" }`, and `{ type: "status", payload }`; short-circuit `copyText` (posting `{ type: "notice", message: "Copied to clipboard", source: "action" }`) and `probeModels` (posting `{ type: "modelsInventory", payload }` or `{ type: "notice", ..., error: true, source: "action" }`) without triggering `refreshStatus(false)`; tag 15s poll error notices with `source: "poll"`.
    *   In `extensions/vscode/src/dashboard.ts`: `copyText` calls `vscode.postMessage` directly without setting `state.busy = true`; `probeModels` clears `state.busy = false` on receiving `modelsInventory` or `notice(..., source: "action")`; background `status` ticks and `source: "poll"` notices never clear `state.busy` during an active mutation and never reset `<details id="preset-details">` once `userToggledPreset` is set; `applyDisabled()` disables `button, input, select`.
*   **Proxy Dashboard HTTP Nonced CSP (`proxy/app.py:258-260`, `proxy/dashboard.py`):** Emit `Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline'; script-src 'nonce-<nonce>'; connect-src 'self'; frame-ancestors 'none'` and `Cache-Control: no-store` HTTP response headers with a per-request `secrets.token_urlsafe(16)` nonce substituted into `<script nonce="__CSP_NONCE__">`, escape all new dynamic strings via `esc(...)`, and preserve `"ai-wrap dashboard"` (`tests/test_dashboard.py:14`).

--------------------------------------------------------------------------------

## Alternatives Considered

### Alternative A: Rewrite `status_report()["roi"]` In Place Instead of Additive `offload` + Canonical Projection
*   **Pros:** Removes legacy `roi` key names in one release.
*   **Cons:** Un-upgraded VS Code extensions and proxy UI scripts call `.toLocaleString()` / `.toFixed(4)` on `roi` keys without optional chaining; breaking key removal crashes existing installs immediately.
*   **Reason for Rejection:** Emitting `offload` as the canonical contract while projecting all 7 legacy `roi` keys from the same single-pass snapshot prevents client crashes while eliminating contradictory numbers.

### Alternative B: Probe Ollama Inside `status_report()` vs. On-Demand Clicking
*   **Pros:** Model pickers arrive pre-populated on panel open without pressing `"Scan Installed Models"`.
*   **Cons:** `status_report()` runs every 15 seconds in VS Code's status-bar poller and synchronously inside `open_dashboard`. When Ollama is stopped or misconfigured on `OLLAMA_HOST`, TCP retries block background polling, CLI `status --json`, and MCP frames.
*   **Reason for Rejection:** Keeping `status_report()` strictly 0-network and loading `/api/tags` + `/api/ps` via explicit 2s-timeout probes (`app_probe_models` / `ai-wrap models --json`) isolates network latency from core workflows.

### Alternative C: Native `<select>` Dropdowns in Both MCP App & VS Code vs. Surface-Specific Pickers
*   **Pros:** Uniform markup across both IDE Webviews.
*   **Cons:** Sandboxed Electron / Antigravity MCP App iframes clip native `<select>` popups (`tests/test_mcp_server.py:301` explicitly bans `<select>` and `<datalist>` in `status_app.html`), whereas VS Code extension Webviews render native `<select>` without clipping.
*   **Reason for Rejection:** Using in-DOM chip pickers in `status_app.html` (`test_mcp_server.py:301` stays green) while using native `<select>` in `dashboard.ts` matches each host's UI constraints.

### Alternative D: Heuristic Offline Jaccard Matching vs. Sentence-Punctuation Exact Match Only
*   **Pros:** Matches slightly reworded offline questions when exact lookup misses.
*   **Cons:** Raw word-overlap thresholds fail on order swaps (`"A calls B"` vs. `"B calls A"`) or negations (`"!flag"` vs. `"flag"`), serving misleading cache hits (`hit: true`) that waste more cloud tokens than a cache miss.
*   **Reason for Rejection:** Leading/trailing sentence-punctuation normalization (`_normalize_question`) + fail-open `None` keeps offline lookup deterministic and avoids heuristic word-overlap or operator-stripping collisions.

### Alternative E: Allow `ollama_base_url` / `heavy` Editing and `ollama pull` Over MCP Tools
*   **Pros:** One-click endpoint editing, heavy-slot switching, and model downloads inside IDE sidebars.
*   **Cons:** Because `_APP_ONLY_META` is not server-enforced against prompt-injected tool calls, mutable `base_url` exposes SSRF / diff exfiltration, switching `heavy` from chat sidebars widens VRAM-OOM risk, and `ollama pull` blocks single-threaded MCP stdio for minutes.
*   **Reason for Rejection:** Keep `ollama_base_url` and `heavy` CLI/TOML-only, reject forbidden keys in Python inside `_app_set_models()`, enforce installed tags in MCP, and expose pull commands via copyable CLI text.

--------------------------------------------------------------------------------

## Risks & Mitigations

*   **Non-reentrant OS lock deadlocks (`config.py`, `cache/semantic.py`):** Nested lock calls crash Windows (`EDEADLK`) and hang POSIX; blocking `LK_LOCK` sleeps 1s per contention step. *Mitigation:* Lock once at public entrypoints over `_write_global_config_unlocked()`, reuse `telemetry.db.open_sqlite()` for cache DB locking, guard config writes with `_GLOBAL_CFG_THREAD_LOCK`, and retry `msvcrt.LK_NBLCK` in 5–20ms steps.
*   **Legacy v1 non-Nomic vectors in `semantic_cache.db`:** v1 embedded all models with hardcoded Nomic prefixes. *Mitigation:* Tag non-Nomic migrated v1 rows as `'legacy_nomic'` rather than their model's new `prefix_scheme` so v2 cosine lookups never compare mismatched vector spaces, and prune stale entries via `ai-wrap cache clear --stale`.
*   **Prompt-injected MCP calls to `_APP_ONLY_META` tools:** Host agents can invoke registered tools even with `_APP_ONLY_META`. *Mitigation:* Python-level strict key allowlist (`ollama_base_url`, `base_url`, `verify_installed`, `heavy` rejected), non-`str` type rejection, regex checks, `profile in profiles` validation, role mismatch blocking (`is_embed_model`), and mandatory `verify_installed=True`.
*   **Stale client / bundle drift & wildcard `OLLAMA_HOST` traps:** Un-rebuilt TypeScript assets, frozen proxy `cfg`, or `OLLAMA_HOST=0.0.0.0` mask or break local calls. *Mitigation:* Enforce UI TypeScript builds in CI/Verification Plan, mutate live `cfg` on `mtime_ns` change in `_register_dashboard_routes()`, and normalize `0.0.0.0`/`::`/`[::]` to `localhost` in `resolve_ollama_url()`.
*   **Background 15s polls clobbering active UI state:** VS Code `refreshStatus()` returns fresh `status_report` without `modelsInventory` and triggers `renderAll()`. *Mitigation:* Isolate `modelsInventory`, `dirtyModelsDraft`, `busyActionToken` (`app.ts`) / `source: "action" | "poll"` (`dashboard.ts`), and `userToggledPreset` from background `status` ticks, and skip `refreshStatus()` after `copyText` / `probeModels`.

--------------------------------------------------------------------------------

## Non-Functional Requirements

### Security & Privacy
*   **SSRF & config injection defense:** `app_set_models` enforces an explicit Python key and string-type allowlist rejecting `ollama_base_url`, `base_url`, `verify_installed`, and `heavy`; `save_profile_selection()` enforces `_PROFILE_NAME_RE`, `_MODEL_NAME_RE`, HTTP(S) `urlparse` checks, and `_format_toml_value()` rejection of `None`/control chars/non-finite floats.
*   **XSS, clickjacking & iframe safety:** `ui/mcp-app` and `extensions/vscode` build dynamic DOM nodes via `createElement` / `textContent` (zero `innerHTML` with dynamic data), VS Code keeps nonced CSP, `proxy/app.py:dashboard()` emits per-request nonced HTTP `Content-Security-Policy` headers (`script-src 'nonce-...'`, `frame-ancestors 'none'`) with `esc()` HTML escaping in `proxy/dashboard.py`, and `status_app.html` stays free of `<select>`/`<datalist>`.

### Performance & Latency
*   **Zero-network status fast path:** `status_report()` executes 0 socket/DNS calls, 0 GPU subprocesses, and no `window_usage()` queries on local adapters, reading each repo's telemetry DB in a single SQLite pass.
*   **Fast metadata-first cache & bounded UI probes:** `lookup_qa()` checks exact question text without loading `embedding` BLOBs on exact hits; `probe_local_models()` sets 2-second HTTP timeouts and skips `/api/ps` whenever `/api/tags` fails.

### Rollout & Rollback
*   **Zero-downtime DB & API forward compatibility:** `semantic_cache.db` v2 uses `NOT NULL DEFAULT ''` additive column migration inside `BEGIN IMMEDIATE`, keeping structure readable or rebuildable via `cache clear`; `status_report()` preserves all 7 frozen `roi` keys alongside additive `offload`/`models`/`proxy` blocks.
*   **Rollback boundary:** Phase A2 Stages 1–2 (backend telemetry, cache v2, config lock, CLI/MCP controls) can land and pass all gates independently of Stage 3 UI bundle updates.

--------------------------------------------------------------------------------

## Detailed Implementation Plan

### Stage 1: Backend Telemetry, Partitioned Cache v2 & Config Locking

**Scope:** Items 1–4 (`config.py`, `telemetry/db.py`, `telemetry/usage.py`, `compress/ollama_client.py`, `cache/semantic.py`, `compress/service.py`, `status.py`, `proxy/app.py`, `proxy/engine.py`, `cli.py`) plus unit tests (`tests/conftest.py`, `tests/test_config.py`, `tests/test_telemetry.py`, `tests/test_usage_monitor.py`, `tests/test_cache.py`, `tests/test_status.py` [Create], `tests/test_proxy_app.py`).

#### 1. `src/aiorch/config.py` (Modify)
*   **Type / Scope:** Global Configuration Concurrency, Local Classifier & Validation
*   **Proposed Changes:**
    *   Add `is_local_adapter(adapter: str) -> bool` (`adapter == "ollama"`), `local_provider_names(cfg: GlobalConfig) -> set[str]`, `resolve_ollama_url(cfg=None, env=None) -> str` (consulting `OLLAMA_HOST` only when `cfg is None` or `cfg.ollama.base_url.rstrip("/") == "http://localhost:11434"`, normalizing wildcard `0.0.0.0`/`::`/`[::]`/empty host -> `localhost`, missing scheme -> `http://` + default `11434` ONLY without explicit port, failing open to `"http://localhost:11434"` if malformed), `_PROFILE_NAME_RE`, `_MODEL_NAME_RE`, `_GLOBAL_CFG_THREAD_LOCK = threading.Lock()`, and HTTP(S) `urlparse` validator for `ollama_base_url`. Update `tests/conftest.py:isolated_global_home` with `monkeypatch.delenv("OLLAMA_HOST", raising=False)` for deterministic offline unit tests.
    *   Upgrade `file_lock()` Windows branch (`config.py:88-97`) to retry `msvcrt.LK_NBLCK` in `0.005`–`0.02s` steps up to `10s`, raising `TimeoutError` if exceeded; add `_global_config_lock()`.
    *   Harden `_format_toml_value()` (`config.py:355-363`) to reject `None`, non-finite `float`, `\n`, `\r`, `\x7f`, and control chars (`< 0x20`).
    *   Extract unlocked `_write_global_config_unlocked(*, overwrite: bool = False)` used inside outer-locked `write_global_config()`, `set_global_preset()`, and `save_profile_selection(..., set_default: bool = True)`. Keep `_write_validated_global_toml()` schema-compatible with partial custom TOMLs (`tests/test_config.py:17-35`); validate `clean_name in cfg.profiles` inside `save_profile_selection(..., set_default=True)`; and whenever `"profiles"` is absent from `tomllib.loads(text)` (for **both** `set_default=False` and `set_default=True`), materialize **all** built-in `default_profiles()` sections using `model.model_dump(exclude_none=True)` before patching `[profiles.<clean_name>]`.
*   **Rationale:** Eliminates self-deadlock on fresh installs, serializes concurrent writers, fixes Stage 1 URL resolution and wildcard `OLLAMA_HOST`, preserves existing custom TOMLs and sibling profiles, and closes TOML/option injection holes.

#### 2. `src/aiorch/telemetry/db.py` & `src/aiorch/telemetry/usage.py` (Modify)
*   **Type / Scope:** Local vs. Cloud Usage Isolation, Shared SQLite Opener & ROI Alignment
*   **Proposed Changes:**
    *   In `db.py`: extract `@contextmanager def open_sqlite(db_file, init_locked, *, initialized, lock_path=None, thread_lock=None, timeout=10.0)` (passing `_INITIALIZED_DBS` to keep `tests/test_telemetry.py:172, 238` intact and keeping `PRAGMA journal_mode=WAL;` gated on `cur_ver < target_ver` inside `init_locked`), extract `collect_repo_metrics(root, local_providers)`, update `roi_summary()` to call `collect_repo_metrics()`, credit `savings_daily.compression_tokens` with `net_tokens_saved if raw_est_tokens > 0 else (prompt_tokens + eval_tokens)` in `record_run()`, guard global `quota_events` inserts in `record_request(..., local_providers=None)` with `if status == 200 and not local_flag:` (using `is_local` when non-`None`, else `local_providers` or fail-open `local_provider_names(load_global_config())` -> `{"local"}`), and return `0.0` in `usage_ratio(root, provider, cfg: ProviderConfig)` when `provider == "local" or is_local_adapter(cfg.adapter)`.
    *   In `usage.py`: add `_local_provider_filter(cfg)` via `local_provider_names(cfg)`, switch `usage.py:77` `estimate_cost_usd` to `is_local_adapter(provider_cfg.adapter)`, apply `_local_provider_filter()` across `usage_report()` (`totals`, `breakdown`, `sources`), `_subscription_windows()` (passing `cfg` from `usage.py:432` and wrapping `((subscription = ? OR provider IN (...)) AND provider NOT IN (...))`), and `detect_runaway_loops(*, window_minutes=5, req_threshold=30, token_threshold=150_000, cfg=None)` (`usage.py:219-224`, passing `cfg=active_cfg` at `L459`), include `"sources": []` in empty-DB return, and skip `is_local_adapter(p.adapter)` in `_provider_1h_windows()`.
*   **Rationale:** Prevents zero-cost local/Ollama traffic from inflating `24h` cloud totals or runaway alerts, fixes `savings_daily` double-counting, and unifies SQLite initialization/metric math.

#### 3. `src/aiorch/compress/ollama_client.py` & `src/aiorch/cache/semantic.py` (Modify)
*   **Type / Scope:** Leaf Tag Normalization, Client Error Wrapping & Schema v2 Partitioned Cache
*   **Proposed Changes:**
    *   In `ollama_client.py`: add `canonical_ollama_tag()` (`if last and ":" not in last and "@" not in last and not last.lower().endswith(".gguf")`), apply it inside `ensure_model()` (`L131`), wrap `(httpx.HTTPError, ValueError, TypeError)` as `OllamaOfflineError`/`OllamaError`, and validate parsed JSON dict/list payloads + finite non-empty embedding vectors.
    *   In `semantic.py`: reuse `telemetry.db.open_sqlite()`, bump `CACHE_SCHEMA_VERSION = 2`, add `prefix_scheme_for_model()`, `format_embed_input()`, leading/trailing sentence-punctuation `_normalize_question()`, locked `BEGIN IMMEDIATE` migration adding `prefix_scheme` + `'nomic'`/`'legacy_nomic'` backfill (keeping `idx_qa_cache_ns_sha` only), two-pass `lookup_qa()` (`ORDER BY id DESC`, metadata-only exact check first -> `OllamaError` fail-open `None` -> partitioned cosine pass), deleted-row safe `_record_and_return_match()` gating `record_cache_hit()` on `SESSION_STATE.json`, 14-day + 500-row pruning in `store_qa()`, `clear_cache(..., stale_only, model)`, and `cache_stats()` returning `stale_entries = 0` when `current_head_sha == ""`.
*   **Rationale:** Eliminates import cycles and cross-model vector corruption, avoids unnecessary BLOB reads on exact hits, keeps offline code-symbol exact lookups safe, and bounds stale cache storage.

#### 4. `src/aiorch/compress/service.py`, `src/aiorch/status.py`, `src/aiorch/proxy/app.py`, `src/aiorch/proxy/engine.py` & `src/aiorch/cli.py` (Modify)
*   **Type / Scope:** Fail-Open Profile Helper, Zero-Network Canonical Status & Mtime Proxy Refresh
*   **Proposed Changes:**
    *   In `compress/service.py`: add fail-open `resolve_active_profile(root, *, global_cfg=None, profile_override=None)` and wire `config.resolve_ollama_url()` into `make_client()`.
    *   In `status.py`: update `status_report(root, cfg=None, *, profile_override=None)` (`status.py:104`), guard uninitialized repos (`not db_path(root).exists()`), call `collect_repo_metrics()`, add additive `offload`, `models` (`config.resolve_ollama_url(cfg)`), `handoff.hook_receipt`, `proxy` (`has_cloud_providers`), and v3 `recent.compressions` fields, project all 7 legacy `roi` keys (`compression_tokens = compression_net + compression_legacy`; `est_cost_saved_usd` covering both), set `providers["local"]["model"] = profile.coder`, skip `window_usage()` / `usage_ratio()` on local adapters (emitting `"usage_ratio": 0.0`, `"window": {"requests": 0, "tokens": 0}`), and keep helpers `C90 <= 10`. Create `tests/test_status.py`.
    *   In `proxy/app.py`, `proxy/engine.py` & `cli.py`: switch `proxy/engine.py:325` to `is_local_adapter(provider_cfg.adapter)`; add `profile_override: str | None = None` to `create_app()` (validating `cfg.profile(profile_override)` and applying `cfg.default_profile = profile_override` before `build_adapters(cfg)`), pass `profile_override=profile` from `cli.py:serve()` with `global_cfg=None`, initialize `last_stat` `(st.st_mtime_ns, st.st_size)` at startup, extend `_register_dashboard_routes(app, root, cfg, *, adapter_map, watch_config, profile_override, last_stat)`, check `last_stat` inside `/api/status` under `threading.Lock()` when `watch_config = (global_cfg is None)`, validate `new_coder = disk_cfg.profile(profile_override or disk_cfg.default_profile).coder` inside `try ... except (OSError, ConfigError)` before mutating shared `cfg` + `adapter_map["local"].model` in place (advancing `last_stat` only after success while preserving injected test providers), and call `status_report(root, cfg, profile_override=profile_override)`.
*   **Rationale:** Keeps `status_report()` 0-network, unifies `roi` and `offload`, fixes local quota checks, and keeps live proxy `/api/status` synced with disk model edits.

**Stage 1 Verification Gate:** Run `uv run pytest tests/test_config.py tests/test_telemetry.py tests/test_usage_monitor.py tests/test_cache.py tests/test_status.py tests/test_proxy_app.py -q`, confirm 0-network behavior in `status.py` and 100% branch coverage on `_migrate_cache_schema()`, and run `uv run ruff check .`.

--------------------------------------------------------------------------------

### Stage 2: On-Demand Model Discovery, CLI & MCP Control Plane

**Scope:** Items 5–7 (`system/probe.py`, `system/recommender.py`, `system/wizard.py`, `system/models.py` [Create], `cli_monitors.py`, `cli.py`, `mcp/tools.py`) plus unit/integration tests (`tests/test_models.py` [Create], `tests/test_cli.py`, `tests/test_mcp_server.py`).

#### 5. `src/aiorch/system/probe.py`, `src/aiorch/system/recommender.py` & `src/aiorch/system/wizard.py` (Modify)
*   **Type / Scope:** Shared URL Normalization & Public Model Catalog Helpers
*   **Proposed Changes:**
    *   In `probe.py`: delegate `_resolve_ollama_url(cfg=None, env=None)` to `config.resolve_ollama_url(cfg, env)`.
    *   In `recommender.py` & `wizard.py`: reuse `canonical_ollama_tag()` (`wizard.py:71, 248`) and add `recommender.catalog_suggestions(role)` supporting `"router"`, `"coder"`, `"embed"`, and `"embed_model"` returning `[{"tag", "est_size_gb", "score", "note"}]` directly from `_BUILTIN_CATALOG`.
*   **Rationale:** Fixes wildcard `OLLAMA_HOST` connections, removes duplicated `:latest` normalization, and provides typed catalog recommendations.

#### 6. `src/aiorch/system/models.py` (Create)
*   **Type / Scope:** Fast On-Demand Local Model Registry & Switcher (`D5`-safe)
*   **Proposed Changes:**
    *   Implement `is_embed_model(tag)`, `probe_local_models(root, *, check_ollama=True, client=None)`, and `switch_profile_models(root, ..., set_default=False, verify_installed=True, client=None)` matching Component Spec §4 JSON schemas (2s timeouts, `/api/ps` short-circuit, zero `detect_gpus()` subprocesses, `target_profile in global_cfg.profiles`, `canonical_ollama_tag()` matching, `is_embed_model` role sanity check, and `target_profile == effective_profile` scoped `cache_partition_changed` notice). Create `tests/test_models.py`.
*   **Rationale:** Decouples fast on-demand model control from CLI/MCP adapters and enforces safety invariants centrally.

#### 7. `src/aiorch/cli_monitors.py`, `src/aiorch/cli.py` & `src/aiorch/mcp/tools.py` (Modify)
*   **Type / Scope:** CLI (`models`, `cache clear --stale`) & App-Only MCP Tools (`app_probe_models`, `app_set_models`, `_status_tool_result`)
*   **Proposed Changes:**
    *   In `cli_monitors.py`: register `models_app` (`ai-wrap models [--path] [--json] [--no-ollama]` with `if ctx.invoked_subcommand is not None: return` in callback, and `ai-wrap models set [--path] [--profile] [--router] [--coder] [--heavy] [--embed] [--force] [--json]`), catching `ConfigError` on **both** subcommands (plus `OllamaError` on `set`) to emit `{"ok": false, "error": str(exc)}` on `stdout` when `--json` is set or `Console(stderr=True)` otherwise (`raise typer.Exit(1)`).
    *   In `cli.py`: extend `cache clear` with `--stale` / `--model` and add partition/stale summary lines to `cache stats` while keeping `"Entries: <N>"` (`tests/test_cli.py:175`).
    *   In `mcp/tools.py`: update `_cache_lookup()` JSON with `match_type` / `model`; update `_status_tool_result()` text summary to report `kept_local={tokens:,}t | cloud={cloud_status}` (`"not_tracked"` vs. `f"{tokens:,}t (${cost:.4f})"` while preserving `preset=...`); register `_APP_ONLY_META` tools `app_probe_models` and `app_set_models` (3 roles only: `router`, `coder`, `embed_model`) validating `isinstance(..., str)` values and rejecting `ollama_base_url`/`base_url`/`verify_installed`/`heavy`. Update `tests/test_mcp_server.py`.
*   **Rationale:** Exposes model management on CLI and MCP without SSRF/VRAM-OOM hazards or breaking legacy CLI/MCP test expectations.

**Stage 2 Verification Gate:** Run `uv run pytest tests/test_models.py tests/test_cli.py tests/test_mcp_server.py tests/test_cache.py -q`, confirm 100% branch coverage on `system/models.py`, and run `uv run ruff check .`.

--------------------------------------------------------------------------------

### Stage 3: Three-Surface UI Updates & Strict E2E

**Scope:** Items 8–10 (`ui/mcp-app/src/template.html`, `ui/mcp-app/src/app.ts`, rebuilt `src/aiorch/mcp/assets/status_app.html`, `extensions/vscode/src/extension.ts`, `extensions/vscode/src/dashboard.ts`, `src/aiorch/proxy/app.py`, `src/aiorch/proxy/dashboard.py`) plus E2E (`scripts/e2e_lifecycle.py`) and UI/packaging tests (`tests/test_dashboard.py`, `tests/test_mcp_server.py`, `tests/test_packaging.py`).

#### 8. `ui/mcp-app/src/template.html`, `ui/mcp-app/src/app.ts` & `src/aiorch/mcp/assets/status_app.html` (Modify)
*   **Type / Scope:** Antigravity MCP App Bundle
*   **Proposed Changes:**
    *   Implement `This Repo · All-Time` / `All Repos · 24h` scope badges, validated `hook_receipt.session_start` badge (`Number.isFinite(Date.parse(ts))`), `<details id="preset-details">` collapse (`userToggledPreset` guarded), `#handoff-drawer` in-DOM confirm preview (zero `window.confirm()`), separated `Switch IDE` (`app_prepare_resume`) vs. `Mark Rate-Limited Tool` (`app_set_cooldown`), 3-role in-DOM chip pickers (`#models-panel`, zero `<select>`/`<datalist>`), guarded `extractReport()`, dedicated `probeModels()` caller, preserved `modelsInventory` / dirty drafts / `busyActionToken`, off-screen `<textarea>` (`position: fixed; left: -9999px; top: 0; opacity: 0;`) in `tryCopyText()`, `Recent Compressions` v3 fields, and `setBusy()` covering buttons + inputs.
    *   Rebuild with `npm run typecheck && npm run build` verifying `status_app.html < 1 MB` and zero `<select`/`<datalist` (`tests/test_mcp_server.py:301`, `tests/test_packaging.py:38`).
*   **Rationale:** Fixes unsafe single-click actions and hidden cooldown side effects while keeping the MCP App iframe-compatible and visually separated by scope.

#### 9. `extensions/vscode/src/extension.ts` & `extensions/vscode/src/dashboard.ts` (Modify)
*   **Type / Scope:** VS Code Status Bar & Nonce-CSP Webview
*   **Proposed Changes:**
    *   In `extension.ts`: update `renderStatusBar()` (`<fmtTok> kept local` + two-plane tooltip), parse JSON `.error` from `stdout` in `execCli()` before falling back to `stderr?.trim() || stdout?.trim() || err.message`, validate `PROFILE_NAME_RE`/`MODEL_NAME_RE`, handle `DashboardMessage` (`probeModels`, `setModels`, `copyText`, `prepareResume`), and short-circuit `copyText` / `probeModels` (posting `{ type: "notice", ..., source: "action" }` / `{ type: "modelsInventory", payload }`) without calling `refreshStatus(false)` while tagging 15s poll errors with `source: "poll"`.
    *   In `dashboard.ts`: add scope cards, validated `hook_receipt.session_start` badge, conditional `<details id="preset-details">` (`userToggledPreset` guarded; never collapsed when `source === "proxy"`), separated `Switch IDE` vs. cooldown card, native `<select>` 3-role pickers preserving `modelsInventory` + drafts across 15s ticks, `copyText` bypassing `state.busy`, `probeModels` clearing `state.busy` on `modelsInventory`/`source: "action"` (`source: "poll"` never unlocks `state.busy`), and `applyDisabled()` disabling `button, input, select`. Compile with `npm run typecheck && npm run compile`.
*   **Rationale:** Eliminates VS Code IPC stderr loss, tick-induced state resets, and silent cooldowns while giving native picker usability.

#### 10. `src/aiorch/proxy/app.py`, `src/aiorch/proxy/dashboard.py` & `scripts/e2e_lifecycle.py` (Modify)
*   **Type / Scope:** Proxy Web Dashboard, HTTP Nonced CSP & Strict Lifecycle Integration
*   **Proposed Changes:**
    *   In `proxy/app.py:dashboard()` (`L258-260`) & `proxy/dashboard.py`: serve HTML with `Cache-Control: no-store` and per-request `secrets.token_urlsafe(16)` nonce in HTTP `Content-Security-Policy` (`default-src 'none'; style-src 'unsafe-inline'; script-src 'nonce-<nonce>'; connect-src 'self'; frame-ancestors 'none'`) plus matching `<script nonce="__CSP_NONCE__">`, preserve `"ai-wrap dashboard"` (`tests/test_dashboard.py:14`), update card copy (`This Repo · All-Time` / `All Repos · 24h`, `Proxy Local Ratio`, v3 compressions, read-only models line, `hook_receipt.session_start`), escape all dynamic fields via `esc(...)`, and keep `Routing Preset` uncollapsed.
    *   In `scripts/e2e_lifecycle.py`: verify `offload`, `models`, `handoff.hook_receipt`, `app_probe_models`, cooldown-free `app_prepare_resume`, and rebuilt `status_app.html`.
*   **Rationale:** Hardens the local HTTP dashboard against XSS/clickjacking with nonced HTTP CSP headers and verifies end-to-end Phase A2 contracts under strict lifecycle assertions.

**Stage 3 Verification Gate:** Run all TypeScript UI builds (`ui/mcp-app` + `extensions/vscode`) and execute the full `Verification Plan` below across all unit, coverage, lint, `D5`, packaging, and strict E2E checks.

--------------------------------------------------------------------------------

## Verification Plan

All verification runs offline (zero live network / zero cloud tokens):

1.  **Lint & Formatting:** `uv run ruff check .` (0 errors, `C90 <= 10`) and `uv run ruff format --check` on all touched and created files (0 formatting drift).
2.  **Test Suite & Branch Coverage:** `uv run pytest -q` (updating assertions in `tests/test_mcp_server.py`, `tests/test_cache.py`, `tests/test_telemetry.py`, `tests/test_usage_monitor.py`, `tests/test_config.py`, `tests/test_cli.py`, `tests/test_dashboard.py`, `tests/test_proxy_app.py`, `tests/test_packaging.py` plus new `tests/test_status.py` and `tests/test_models.py`), followed by `uv run --no-sync --with pytest-cov pytest tests/test_cache.py tests/test_models.py tests/test_config.py tests/test_status.py -q --cov=aiorch.cache.semantic --cov=aiorch.system.models --cov=aiorch.status --cov-branch --cov-report=term-missing` confirming 100% branch coverage on `_migrate_cache_schema()` and `system/models.py`.
3.  **Invariant Guards:** Dedicated unit/integration tests proving (a) 0 socket calls inside `status_report()`, (b) `_app_set_models` rejects `ollama_base_url`, `heavy`, non-strings, and missing tags, (c) concurrent threads/processes updating `~/.ai-wrap/config.toml` and migrating `semantic_cache.db` never deadlock, (d) `status_app.html` stays `< 1 MB` without `<select>`/`<datalist>`, and (e) `/dashboard` emits a per-request nonced HTTP `Content-Security-Policy` header with `frame-ancestors 'none'`.
4.  **TypeScript UI Builds:** `npm run typecheck && npm run build` inside `ui/mcp-app/`, and `npm run typecheck && npm run compile` inside `extensions/vscode/`.
5.  **Packaging, E2E & Integrity:** `uv build` (preserving 4 core dependencies), `uv run python scripts/e2e_lifecycle.py --strict --use-dev` (0 `FAIL`, 0 `WARN`), and `uv run ai-wrap validate`.

--------------------------------------------------------------------------------

## Implementation & Enhancement Progress

| Item | Status | Notes |
| :--- | :--- | :--- |
| Phase A1 (Stages 1–3) | Complete (`87540cd`, pushed) | Deterministic skeletons, captures, fidelity gate, SQLite v3, hook receipts |
| Phase A2 Stage 1: Telemetry, cache v2 & config locking | Complete | `config.py`, `telemetry/db.py`, `telemetry/usage.py`, `ollama_client.py`, `cache/semantic.py`, `compress/service.py`, `status.py`, `proxy/app.py`, `proxy/engine.py`, `cli.py` |
| Phase A2 Stage 2: Model discovery, CLI & MCP controls | Complete | `system/probe.py`, `system/recommender.py`, `system/wizard.py`, `system/models.py` (Create), `cli_monitors.py`, `cli.py`, `mcp/tools.py` |
| Phase A2 Stage 3: Three-surface UI & E2E verification | Complete | `ui/mcp-app/`, `status_app.html` (`551729` bytes), `extensions/vscode/`, `proxy/app.py` (nonced HTTP CSP), `proxy/dashboard.py`, `tests/test_dashboard.py`, `scripts/e2e_lifecycle.py` (`77 PASS, 0 WARN, 0 FAIL`) |
| Future: Phase A3 (`llama-server` / OpenAI-compatible backend) | Planned | Separate design doc (`compress/backend.py`, split `embed_base_url`) |
| Future: Spine B (Marketplace publishing, `.vsix` releases, `AGENTS.md`, `README.md`) | Deferred | Separate distribution brief |

--------------------------------------------------------------------------------

## Additional Resources

*   Umbrella brainstorm RFC: [verifiable-local-offload.md](verifiable-local-offload.md)
*   Phase A1 technical design: [phase-a1-deterministic-offload.md](phase-a1-deterministic-offload.md)
*   Architecture guardrails (`D5` boundary): [ARCHITECTURE.md](../../.ai-context/ARCHITECTURE.md)
*   Architectural decisions (`D-0007`, `D-0009`, `D-0010`): [DECISIONS.md](../../.ai-context/DECISIONS.md)

--------------------------------------------------------------------------------

## Future Improvements

*   **Phase A3 (separate design doc):** Extract 4-method `LocalRuntime` HTTP protocol (`compress/backend.py`), capability flags (`can_pull`, `can_list_models`, `can_switch_model`, `can_embed`, `can_inspect_loaded`), optional separate `embed_base_url`, and capability-gated UI badges for `llama-server` / OpenAI-compatible local servers.
*   **Spine B (separate distribution brief):** Automate VS Code Marketplace / Open VSX `.vsix` releases, add `AGENTS.md` rule shims, and overhaul `README.md` with plain-English workflows.
