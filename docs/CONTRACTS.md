# ai-wrap `1.x` Frozen Contracts

This document defines the stable `1.x` machine contracts for `ai-wrap`, locked by [`tests/test_contracts.py`](../tests/test_contracts.py).

## SemVer Compatibility Policy (`1.x`)

- **Additive-only evolution:** Minor and patch releases in `1.x` may add optional fields, new MCP tools/resources, or new `--format` values, but must **never** remove, rename, or narrow the type of any field, tool, resource, prompt, or hook slot specified below.
- **Breaking changes:** Any removal, rename, or incompatible schema change requires either a major version bump (`2.0.0`) or an explicit schema version increment (`version` / `schema_version`).
- **Module & dependency guarantees:** The core package keeps its 4 runtime dependencies (`typer`, `httpx`, `pydantic`, `rich`), preserves `D5` module isolation (`state/`, `compress/`, `cache/`, `telemetry/`, `system/`, `hooks.py`, `mcp/` never import `proxy/` or `router/`), and keeps `aiorch.hooks` and `aiorch.compress.filtering` 100% Python stdlib.

---

## Contract 1 — `.ai-context/SESSION_STATE.json` (Schema `version: 1`)

Source: [`src/aiorch/state/schema.py`](../src/aiorch/state/schema.py).

| Field | Type | Default | Owner | Notes |
| :--- | :--- | :--- | :--- | :--- |
| `version` | `int` | `1` | Schema | Frozen at `1` for `1.x`. |
| `project` | `{name: str, stack: Stack}` | — | Init | `Stack`: `"ts-next" \| "python" \| "mixed" \| "generic"` (default `"mixed"`). |
| `current_objective` | `str` | `""` | Human | Preserved by `handoff update` unless explicitly passed. |
| `guardrails` | `list[str]` | `[]` | Human | Preserved unless explicitly updated or cleared. |
| `completed_steps` | `list[{description: str, commit: str \| null}]` | `[]` | Human / Git | New git commits append here whenever the handoff is refreshed: `handoff update` (unless `--no-commits`), `handoff generate`, `resume`, MCP `update_handoff` (unless `no_commits` is true) and MCP `prepare_resume`. Each commit is listed once, by its abbreviated id; after a rebase, amend or reset the same change can be listed again under its new id. When the context was created before the first commit, the first refresh lists at most the newest 20 commits. |
| `active_working_set` | `list[{path: str, purpose: str}]` | `[]` | Human | Prioritized in repo map and diff filtering. |
| `known_issues` | `list[str]` | `[]` | Human | Preserved unless explicitly updated or cleared. |
| `next_action` | `str` | `""` | Human | Preserved unless explicitly updated. |
| `active_provider` | `str` | `"local"` | Auto | Active provider label (`local`, `claude`, `gemini`, ...). |
| `ai_brief` | `str` | `""` | Auto | Latest distilled diff brief; cleared when `head_sha` advances. |
| `branch` | `str` | `""` | Auto | Current git branch. |
| `head_sha` | `str \| null` | `null` | Auto | Current `HEAD` SHA. |
| `recent_commits` | `list[{sha: str, subject: str, date: str}]` | `[]` | Auto | Recent git commits (`YYYY-MM-DD`). |
| `working_tree_changes` | `list[{status: str, path: str}]` | `[]` | Auto | Git porcelain XY entries. |
| `updated_at` | `datetime` (ISO-8601 UTC) | now | Auto | Refreshed on save. |

**Machine-local exclusions (never stored in `SESSION_STATE.json`):**
- `last_verification` lives in `.ai-context/local/telemetry.db` (`runtime_state`).
- Lifecycle hook receipts live in `.ai-context/local/last_hook.json`.

---

## Contract 2 — `ai-wrap status --json` & Proxy `/api/status`

Source: [`src/aiorch/status.py`](../src/aiorch/status.py).

**Operational guarantee:** `status_report()` performs **zero** network requests and **zero** GPU/Ollama subprocess calls.

### Top-Level Keys (15)

- `version` (`str`)
- `preset` (`"max_quality" | "balanced" | "quota_saver"`)
- `failover_threshold` (`float`)
- `providers` (`dict[str, dict]`) — configured cloud/local providers and active cooldown projections
- `active_cooldowns` (`list[dict]`)
- `roi` (`dict`) — legacy 7-key numeric projection:
  `local_tokens`, `cloud_tokens`, `offload_ratio`, `compression_tokens`, `cache_hits`, `cache_tokens_saved`, `est_cost_saved_usd`
- `offload` (`dict`):
  - `offload.repo` (12 keys): `tokens_kept_out_of_cloud`, `compression_runs`, `compression_net_tokens_saved`, `compression_local_compute_tokens`, `compression_by_kind` (`dict[str, {runs, net_tokens_saved}]` with canonical `shell`, `tier0`, `diff`, `log`), `tier0_runs`, `cache_hits`, `cache_tokens_saved`, `cache` (`{entries, fresh_entries, scoped_entries, stale_entries}`), `local_proxy_tokens`, `cloud_proxy_tokens`, `proxy_offload_ratio`
  - `offload.global` (5 keys): `cloud_tracked`, `cloud_24h_tokens`, `cloud_24h_requests`, `cloud_24h_cost_usd`, `cloud_sources`
- `models` (`dict`, 13 keys):
  `active_profile`, `profile_source`, `router`, `coder`, `heavy`, `embed_model`, `ollama_base_url`, `backend`, `base_url`, `embed_backend`, `embed_base_url`, `capabilities`, `cache_partition`
  - `models.capabilities` (6 keys): `backend`, `can_pull`, `can_inspect_loaded`, `can_switch_model`, `can_switch_embed`, `can_embed`
  - `models.cache_partition` (2 keys): `model`, `prefix_scheme`
- `proxy` (`dict`, 1 key): `has_cloud_providers` (`bool`)
- `setup` (`dict`, 1 key): `shell_guard` (`bool`)
- `daily_savings` (`list[dict]`)
- `recent` (`dict`, 2 keys): `requests` (`list[dict]`), `compressions` (`list[dict]`)
- `handoff` (`dict | null`) — `null` when uninitialized; when initialized (12 keys):
  `objective`, `next_action`, `active_provider`, `stale_commits`, `branch`, `head_sha`, `guardrails`, `known_issues`, `active_working_set`, `last_verification`, `hook_receipt`, `warm_context` (`{exists, stale, head_match, generated_at, hot_symbols_count, hot_symbols_chars, cached_qa_topics_count, dirty_files_count}`)
- `usage_summary` (`dict`, 3 keys): `totals_24h`, `windows`, `runaway_alerts`
- `context_budget` (`dict`, 7 keys): `total_tokens`, `window_tokens`, `utilization_pct`, `warning_count`, `warnings`, `warning_details` (`list[{code, target, category, message}]`), `largest_items` (`list[{name, category, tokens}]`)

---

## Contract 3 — MCP Stdio Surface (`PROTOCOL_VERSION = "2025-06-18"`)

Sources: [`src/aiorch/mcp/server.py`](../src/aiorch/mcp/server.py), [`src/aiorch/mcp/tools.py`](../src/aiorch/mcp/tools.py).

- Every tool exposes an optional `path` (`string`) property in `inputSchema.properties`.
- Every tool sets `annotations.destructiveHint = false` and `annotations.openWorldHint = false`.

### Model-Facing Tools (18)

| Tool | Required Args | Read-Only | Notes |
| :--- | :--- | :--- | :--- |
| `get_handoff` | `—` | `true` | `HANDOFF.md`, `SESSION_STATE.json`, and git staleness. |
| `get_architecture` | `—` | `true` | Contents of `.ai-context/ARCHITECTURE.md`. |
| `get_decisions` | `—` | `true` | Contents of `.ai-context/DECISIONS.md`. |
| `update_handoff` | `—` | `false` | Updates human handoff fields and refreshes git facts. |
| `record_decision` | `title`, `decision` | `false` | Appends `D-NNNN` entry to `DECISIONS.md`. |
| `compress_diff` | `—` | `true` | Deterministic diff skeleton + optional verified overlay. |
| `compress_log` | `log_text` | `true` | Deterministic log skeleton + optional verified overlay. |
| `get_status` | `—` | `true` | Full `status_report()` JSON. |
| `run_tier0` | `—` | `true` | Runs allowlisted Tier 0 check or lists checks. |
| `cache_lookup` | `question` | `true` | Semantic/exact repo Q&A lookup (optional `include_stale`; returns soft-stale hints `stale`, `stale_reason`, `changed_files`, `stale_hint`). |
| `cache_store` | `question`, `answer` | `false` | Stores verified Q&A entry (optional `related_files` for schema v3 SHA-256 content scoping across commits/worktrees). |
| `open_dashboard` | `—` | `true` | Binds `ui://ai-wrap/status.html` (`aux_pane` + `global` titled `ai-wrap`). |
| `get_repo_map` | `—` | `true` | Token-budgeted AST/regex structural symbol map. |
| `sync_ide` | `—` | `false` | Writes/cleans gitignored IDE shims (`claude`, `cursor`, `cline`, `copilot`, `agents`). |
| `doctor` | `—` | `true` | Hardware, local runtime, IDE, and repo readiness report. |
| `get_usage` | `—` | `true` | Multi-window quota/spend report. |
| `get_context_budget` | `—` | `true` | Context-window token audit across `.ai-context/`, repo map, and shims. |
| `get_history` | `—` | `true` | Queries recent requests, compressions, and handoff checkpoints. |

### App-Only UI Tools (7)

All 7 tools set `_meta = {"ui": {"visibility": ["app"]}}`:

| Tool | Required Args | Read-Only |
| :--- | :--- | :--- |
| `app_refresh_status` | `—` | `true` |
| `app_set_preset` | `preset` | `false` |
| `app_clear_cooldown` | `provider` | `false` |
| `app_set_cooldown` | `provider` | `false` |
| `app_prepare_resume` | `—` | `false` |
| `app_probe_models` | `—` | `true` |
| `app_set_models` | `—` | `false` |

### Resources (5) & Prompts (1)

- **Resources:**
  - `ai-context://handoff` (`text/markdown`)
  - `ai-context://architecture` (`text/markdown`)
  - `ai-context://decisions` (`text/markdown`)
  - `ai-context://session-state` (`application/json`)
  - `ui://ai-wrap/status.html` (`text/html;profile=mcp-app`)
- **Prompts:**
  - `handoff_brief` (0 arguments)

---

## Contract 4 — Pure-Stdlib Lifecycle Hooks & `last_hook.json` (`schema_version: 1`)

Source: [`src/aiorch/hooks.py`](../src/aiorch/hooks.py).

- **Formats (`--format`):** `auto | antigravity | claude | cursor | codex`.
- **Fail-open guarantee:** `ai-wrap hook-event <event>` always emits valid JSON on stdout, exits `0`, performs zero SQLite writes, and imports only Python stdlib modules (plus pure-stdlib `aiorch.compress.filtering` helpers: `scrub_secrets`, `shared_context_root`, `read_git_head_sha`). `pre-tool` writes no slot in `last_hook.json`.
- **Receipt file (`.ai-context/local/last_hook.json`):**
  - Top-level keys: `schema_version` (`1`), `ts` (`str`), `event` (`"session_start" | "stop"`), plus non-clobbering slots `session_start` and `stop`.
  - `session_start` slot keys: `ts`, `format`, `injected_chars`, `truncated`.
  - `stop` slot keys: `ts`, `format`, `shims_refreshed`.
