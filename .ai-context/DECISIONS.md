# Decisions — ai-wrap

Append-only ADR-lite log. Purpose: prevent a newly switched-in model or IDE from
reverting prior work because it cannot see *why* a choice was made. One entry per
significant decision; never rewrite history — supersede with a new entry instead.

Format:

```
## D-NNNN — <short title>
- Date: YYYY-MM-DD
- Status: proposed | accepted | superseded by D-MMMM
- Decision: <what was decided>
- Rationale: <why, including alternatives rejected>
- Consequences: <what this constrains going forward>
```

---

## D-0001 — Adopt the ai-wrap state & handoff protocol

- Date: 2026-12-05
- Status: accepted
- Decision: Project state lives in `.ai-context/` (tracked markdown + JSON) with
  machine-local telemetry in `.ai-context/local/` (gitignored). Handoffs between
  IDEs/providers use `HANDOFF.md` + `SESSION_STATE.json`, refreshed via
  `ai-wrap handoff update` at every checkpoint.
- Rationale: eliminates manual context reconstruction when switching between
  Antigravity, VS Code and CLI agents; keeps project memory provider-agnostic
  and diff-able in git; zero cloud calls required (subscription-friendly).
- Consequences: all agents must read `HANDOFF.md` before acting and must not
  edit auto-generated sections by hand.

## D-0002 — Split optional [proxy] extra, move quotas global, and harden MCP stdio

- Date: 2026-12-07
- Status: accepted
- Decision: Keep core `ai-wrap` at 4 dependencies (`typer`, `httpx`, `pydantic`, `rich`),
  move `fastapi`/`uvicorn` into `ai-wrap[proxy]`, move rolling 60-minute `quota_events`
  and `cooldowns` to machine-global `~/.ai-wrap/telemetry.db`, track `active_provider`
  in repo `runtime_state` instead of git-tracked `SESSION_STATE.json`, and keep the
  hand-rolled MCP stdio server for Core v0.2 with `ToolAnnotations`, `prompts/list`,
  and `compress_log`.
- Rationale: Lean `uvx ai-wrap` installs for subscription-IDE users (preserving D5),
  accurate cross-repo API-key rate-limit protection without dirtying git state, and
  zero-dependency startup speed over stdio while keeping `aiorch/mcp/` swappable.
- Consequences: `ai-wrap serve` fails with install instructions when `[proxy]` is
  absent; proxy tests run against `dev` dependencies; future MCP Apps (`ui://`) will
  reside in an optional extra rather than bloating core.

## D-0003 — Zero-dep SQLite semantic cache, allowlisted Tier 0 runner, and Antigravity plugin

- Date: 2026-12-07
- Status: accepted
- Decision: Implement the repo-scoped semantic Q&A cache (`aiorch.cache.semantic`)
  using Python stdlib `array('f')` + `math.fsum` cosine over SQLite and Ollama
  `/api/embed` (`nomic-embed-text` with `search_document:` / `search_query:` prefixes,
  `embed_num_gpu=0` on `6gb` profiles, invalidated by `head_sha`), add an allowlisted
  argv-only Tier 0 runner (`aiorch.state.tier0`, zero `shell=True`), roll up daily ROI
  in `savings_daily`, expose `status --json`, and ship `plugins/antigravity/`.
- Rationale: Preserves the 4-dependency core install (no `sqlite-vec`/`numpy` wheel
  or C-extension loading assumptions), prevents 6 GB VRAM eviction of the coder model,
  and lets subscription IDEs offload deterministic checks and recurring repo Q&A via MCP.
- Consequences: `run_tier0` only executes stack defaults or explicit `.ai-context/config.toml`
  `[checks]` argv lists; semantic cache entries miss automatically after new commits.

## D-0004 — Pre-bundled single-file MCP App (ui://) and dual-mode VS Code extension

- Date: 2026-12-07
- Status: accepted
- Decision: Keep `aiorch.mcp.server` zero-dependency (extending `ToolDef`/`ResourceDef` with
  `_meta` and `ToolResult.structuredContent`), compile the `@modelcontextprotocol/ext-apps` UI
  in `ui/mcp-app/` with `esbuild` into a committed single-file HTML asset
  (`src/aiorch/mcp/assets/status_app.html`, overridable via `AI_WRAP_APP_HTML`), and ship a
  TypeScript VS Code status-bar extension (`extensions/vscode/`) that reads `/api/status` when
  `ai-wrap serve` is up and falls back to `ai-wrap status --json` / `ai-wrap preset` via `execFile`.
- Rationale: Python users running `uvx ai-wrap mcp` get an interactive SEP-1865 MCP App
  (with Antigravity `aux_pane` + `global` entrypoints and app-only mutation tools) with zero
  Node.js runtime or network dependency, strict iframe CSP compliance, and no D5 proxy import;
  VS Code users get live status/preset/handoff controls even without running `ai-wrap serve`.
- Consequences: Edits to `ui/mcp-app/src/` must run `npm run build` to refresh `status_app.html`;
  `app_set_preset` and `app_clear_cooldown` execute mutations directly via `config` and
  `telemetry.db` while keeping `mcp/` isolated from `proxy/` and `router/`.

## D-0005 — Zero-dep AST/regex repo map, .git/info/exclude IDE shims, and Anthropic /v1/messages ingress

- Date: 2026-12-07
- Status: accepted
- Decision: Implement structural repo mapping (`aiorch.state.repomap`) using Python stdlib
  `ast` + regex signatures (no `tree-sitter` native wheels), write opt-in IDE rule shims
  (`aiorch.state.ide_sync`) guarded by `<!-- ai-wrap:managed -->` and registered in
  `.git/info/exclude`, and add `POST /v1/messages` + `POST /v1/messages/count_tokens`
  ingress (`aiorch.proxy.anthropic_ingress`) delegating to `handle_chat`.
- Rationale: Preserves the 4-dependency core install while cutting repo discovery tokens and
  eliminating manual IDE rule duplication without dirtying `git status`; lets Claude Code
  CLI (`ANTHROPIC_BASE_URL`) share `ai-wrap serve`'s routing, failover, and ROI metering.
- Consequences: JS/TS/Go/Rust repo maps capture top-level declarations via regex rather than
  full type resolution; existing unmanaged `.claude`/`.cursor`/`.github` rule files are never
  overwritten unless `--force` is passed.

## D-0006 — Zero-dep machine probe, llmfit-backed recommender, and ask-per-IDE setup wizard

- Date: 2026-12-08
- Status: accepted
- Decision: Implement `aiorch.system` (`probe.py`, `recommender.py`, `ide_wire.py`, `wizard.py`)
  using Python stdlib OS/GPU telemetry (Apple Silicon Unified Memory `hw.memsize`, Linux
  sysfs/`nvidia-smi`/`rocm-smi`, Windows `nvidia-smi`/64-bit registry `qwMemorySize`),
  four built-in profiles (`cpu`, `6gb`, `12gb`, `24gb`), optional `llmfit --json` integration
  with a curated built-in hardware fallback, toolchain-aware Tier 0 detection, and thin
  `scripts/install.{sh,ps1}` bootstrappers.
- Rationale: Eliminates manual hardware config and hardcoded `uv`/`npx` assumptions for new
  users on any OS without adding native Python dependencies (`psutil`/`pynvml`), while
  consent-first ask-per-IDE merging (`.ai-wrap.bak`) protects existing IDE MCP setups.
- Consequences: `aiorch.system` stays under the D5 subscription boundary (zero `proxy`/`router`
  imports; cloud keys checked by boolean presence only); `--yes` non-interactive `setup`
  never mutates global IDE configs unless `--write-ide` is explicitly passed.

## D-0007 — Practical real-world viability and anti-over-engineering guardrail

- Date: 2026-12-08
- Status: accepted
- Decision: Every proposed feature in `ai-wrap` must pass a practical, no-nonsense daily-driver
  viability check before being built: (1) passive, zero-token observability only (never scrape
  fragile undocumented IDE internals and never ask agents to burn cloud tokens on bookkeeping
  MCP calls); (2) zero double-entry busywork that duplicates IDE checklists or issue trackers;
  and (3) lean, high-ROI workflows that stay useful after week 3.
- Rationale: Lightweight local developer tools fail when they bloat into mini-PM trackers or
  fragile APM clones. Keeping `ai-wrap` focused on measurable token/quota/context savings and
  provider-agnostic git handoffs preserves both the 4-dependency core and real-world adoption.
- Consequences: Full agent/subagent tree tracing, nested task/subtask managers, and file-read
  tracking are explicitly out of scope; future telemetry additions (usage windows, context
  budgeting, lean history) must rely strictly on passive proxy/CLI/git/local metadata.

## D-0008 — Multi-window usage monitor, context budget monitor, and lean history manager

- Date: 2026-12-08
- Status: accepted
- Decision: Add passive multi-window quota/spend tracking (`aiorch.telemetry.usage` +
  `ai-wrap usage`), deterministic context-footprint auditing (`aiorch.state.context_budget` +
  `ai-wrap context`), and a lean history/checkpoint manager (`aiorch.telemetry.history` +
  `ai-wrap history`), plus passive upstream rate-limit header capture and `X-AI-Wrap-Agent` /
  `User-Agent` client tagging in the optional proxy.
- Rationale: Gives daily-driver visibility into 1h/5h/24h/7d/monthly budgets, per-project
  attribution, runaway retry loops, and context bloat using existing stdlib SQLite + zero
  extra dependencies and zero extra cloud tokens (honoring D5 and D-0007).
- Consequences: Closed subscription balances (Antigravity/Cursor/Copilot) remain opt-in via
  `ai-wrap usage log`; Claude Code JSONL sync (`usage sync`) reads token counts only and
  never stores prompt/response content.

## D-0009 — Deterministic cross-IDE lifecycle hooks, Cline shim, and resume workflow

- Date: 2026-12-08
- Status: accepted
- Decision: Add a pure-stdlib fast lifecycle hook dispatcher (`aiorch.hooks` +
  `aiorch.entrypoint:main`), bundle `src/aiorch/plugins/antigravity/` (including `hooks.json`),
  add idempotent hook wiring for Antigravity and Claude Code in `aiorch.system.ide_wire`, add
  `"cline": ".clinerules/ai-wrap.md"` with `refresh_existing_shims()` in `save_state()`, keep
  `last_verification` in machine-local `runtime_state`, and add `ai-wrap resume` + app-only MCP
  Switch/Resume controls (`app_set_cooldown`, `app_prepare_resume`).
- Rationale: Eliminates manual copy-paste context loss across IDEs and rate-limit switches on
  subscription-only workflows without burning cloud tokens, firing Ollama on every turn, scraping
  private IDE transcripts, or dirtying git-tracked `SESSION_STATE.json`.
- Consequences: Lifecycle hooks remain 100% deterministic (0 LLM calls, always exit `0`); local
  Ollama diff distillation (`--distill`) stays explicit on `ai-wrap resume` / `handoff generate`;
  `.env*`/private keys are excluded and common credential patterns are scrubbed before compression
  or handoff injection.

## D-0010 — Phase A1 deterministic-first reversible offload, fidelity gate, SQLite v3, and pure-stdlib hook receipts

- Date: 2026-12-10
- Status: accepted
- Decision: Implement Spine A Phase A1 inside the 4-dependency pure-Python core: deterministic diff/log skeletons with bounded scrubbed captures under .ai-context/local/logs/captures/, dual-coordinate line remapping for >500 KB logs, pre-trim deterministic fidelity gate with shared cfg.budget_tokens (~55% skeleton / ~45% overlay) and overlay-only net-reduction check, additive lock-guarded SQLite v3 migration on compression_runs, uninitialized-repo write isolation, and pure-stdlib bounded-lock dual-slot last_hook.json receipts.
- Rationale: Removes the hard Ollama requirement on CPU-only/offline machines, prevents unverified small-model hallucinations and ANSI-wrapped secret leakage, preserves v0.8.5 rollback compatibility and status_report()['roi'] JSON stability, and proves IDE startup hook execution without violating D5 or D-0007.
- Consequences: filtering.py stays 100% stdlib; compress diff/log succeed offline with exit 0; Phase A2 (UI telemetry overhaul, semantic cache partitioning, config locking, interactive model pickers) and Phase A3 (llama-server HTTP backend) remain staged in separate design docs. Design: docs/designs/phase-a1-deterministic-offload.md

## D-0011 — Phase A2 scope-separated telemetry, partitioned semantic cache v2, locked global config, 3-role model controls, and three-surface UI updates

- Date: 2026-12-10
- Status: accepted
- Decision: Implement Spine A Phase A2 across three stages inside the 4-dependency pure-Python core: scope-separated telemetry with single-pass offload+roi projection, locked atomic global config writes with full default_profiles() materialization and identifier/URL hardening, schema v2 model-partitioned semantic cache with normalized exact offline lookup and fail-open misses, 0-network status reporting with live proxy reload, fast 3-role CLI/MCP model controls (app_probe_models, app_set_models), and safe three-surface UI updates (in-DOM chips in status_app.html, native select pickers in VS Code, per-request nonced HTTP CSP + Cache-Control: no-store in /dashboard).
- Rationale: Eliminates cross-scope cloud/local telemetry pollution and ROI contradictions without breaking older IDE extensions, prevents cross-model/cross-prefix vector corruption and offline crashes in semantic_cache.db, fixes reentrant OS lock deadlocks and SSRF/TOML injection hazards, and removes single-click send/cooldown footguns across IDE surfaces while preserving D5, D-0007, and zero-select status_app.html invariants.
- Consequences: Phase A2 Stage 1 introduces is_local_adapter()/local_provider_names() and resolve_ollama_url() in config.py, @contextmanager open_sqlite() and collect_repo_metrics() in telemetry/db.py, schema v2 model-partitioned semantic_cache.db with offline sentence-punctuation exact matching, status_report() additive offload/models/hook_receipt blocks alongside 7 compatible roi keys, and atomic mtime-guarded proxy reload; Stage 2 adds 3-role CLI/MCP model controls (heavy stays CLI/TOML-only); Stage 3 updates MCP App, VS Code extension/webview, and nonced proxy dashboard. Design: docs/designs/phase-a2-telemetry-ui-controls.md

## D-0012 — Phase A3 optional OpenAI-compatible local HTTP runtime, split embeddings, and capability gating

- Date: 2026-12-10
- Status: accepted
- Decision: Implement Spine A Phase A3 inside the 4-dependency pure-Python core: optional llama-server / OpenAI-compatible local HTTP backend (backend='ollama'|'openai_compat'|'none'), split embed_backend/embed_base_url with exact-only cache fallback, unified is_local_adapter({'ollama','openai_compat'}), LocalRuntime protocol in compress/backend.py importing one-way from ollama_client.py, and capability-gated CLI/MCP/3-surface UI controls with URL/backend/key-env edits restricted to CLI/TOML.
- Rationale: Enables single-model llama-server, LM Studio, vLLM, and explicit zero-LLM deterministic workflows without C++/CUDA wheels (preserving the 4-dep core), prevents cross-model/bearer-token leaks on split endpoints, preserves Gemini /v1beta/openai proxy failover and existing test monkeypatch seams, and keeps D5, D-0007, and 0-network status invariants intact.
- Consequences: Stage 1 introduces [local_runtime] in config.py (reusing [ollama] timeouts and keeping api_key_for D5-safe inside config.py), compress/backend.py importing one-way from compress/ollama_client.py, exact-only semantic caching when embed_backend='disabled', path-preserving OpenAICompatAdapter for Gemini alongside /v1 normalization for local adapters, and retired_adapters deferred closure in proxy hot-reload. Stage 2 adds capability-gated status/models/doctor/CLI; Stage 3 updates all 3 UI surfaces and strict E2E. Design: docs/designs/phase-a3-openai-compat-runtime.md

## D-0013 — Spine B opt-in AGENTS.md interop, automated .vsix release pipeline, and v0.9.0 lockstep

- Date: 2026-12-11
- Status: accepted
- Decision: Implement Spine B inside the 4-dependency pure-Python core: add opt-in AGENTS.md IDE shim support ("agents" in SHIM_TARGETS and _SHIM_CANDIDATES, excluded from DEFAULT_TARGETS and protected by <!-- ai-wrap:managed -->), automate VS Code .vsix verification and GitHub Release attachment in CI/release workflows with conditional VS Code Marketplace (VSCE_PAT via @vscode/vsce@4.1.1) and Open VSX (OVSX_PAT via ovsx@1.5.0) steps, refresh user-facing documentation around v0.9.0, and atomically bump all 7 manifests plus rebuilt status_app.html to 0.9.0.
- Rationale: Enables Codex CLI, OpenCode, Zed, Amp, and AGENTS.md workflows without creating unexpected root files in non-opted repos, eliminates manual .vsix builds while keeping GitHub Release attachment resilient when registry PATs are unset, avoids bloating extension/devDependencies with @vscode/vsce, and keeps CLI, plugins, MCP App, and VS Code extension versions lockstep.
- Consequences: Adds "agents": "AGENTS.md" to SHIM_TARGETS, ("AGENTS.md", False) to hooks._SHIM_CANDIDATES, and IDE shim tests; ships extension LICENSE, 128x128 RGBA media/icon.png, recursive .vscodeignore globs, ci.yml .vsix zipfile checks, and release.yml vsix-release job + 7-manifest tag guard; refreshes README.md, extensions/vscode/README.md, plugins/antigravity/README.md, and CHANGELOG.md; bumps all 7 manifests and rebuilt status_app.html to 0.9.0. Design: docs/designs/spine-b-distribution-and-docs.md

## D-0014 — Track 2 multi-IDE lifecycle hooks (Cursor, Codex CLI) and OpenAI-compatible E2E verification

- Date: 2026-12-11
- Status: accepted
- Decision: Extend pure-stdlib `aiorch.hooks` and `aiorch.system` (`probe.py`, `ide_wire.py`, `wizard.py`) to detect Codex CLI (`~/.codex` / `$CODEX_HOME` / `codex` binary) and wire idempotent `SessionStart`/`Stop` lifecycle hooks for **Cursor** (`~/.cursor/hooks.json`, `version: 1`, `--format cursor` emitting `{"additional_context": ...}`, `loop_count` stop guard) and **Codex CLI** (`hooks.json`, `--format codex` emitting `hookSpecificOutput.additionalContext`, hooks-only without MCP config). Keep OpenCode on the existing opt-in `AGENTS.md` shim (`ai-wrap sync-ide --target agents`) rather than generating JS/TS plugins. Extend `scripts/e2e_lifecycle.py` with a stdlib loopback Phase 8 (`_OpenAICompatStub` single-slot chat + split multi-model embeddings + Cursor/Codex hook checks) plus optional `--live-openai-compat` / `--live-embed-url` (Phase 9).
- Rationale: Cursor and Codex CLI expose stable declarative JSON hook contracts matching `ai-wrap`'s zero-SQLite, pure-stdlib fast-path (`hooks.py`) and zero-token observability guardrail (`D-0007`), whereas OpenCode's TypeScript Plugin SDK (`@opencode-ai/plugin`) requires runtime JS/TS code outside declarative JSON and is already served cleanly by `AGENTS.md`. Adding an offline Phase 8 loopback stub to `scripts/e2e_lifecycle.py` guarantees end-to-end verification of `openai_compat` chat streaming, split embeddings, and capability-gated UI/MCP refusals on every `--strict` run even when `llama-server` is not installed, while `--live-openai-compat` supports one-command smoke testing against real `llama-server` / LM Studio instances.
- Consequences: `hooks.py` stays 100% pure-stdlib with `--format auto|antigravity|claude|cursor|codex`; Cursor auto-detection (`workspace_roots` or lowercase `sessionStart`/`stop`) runs before the generic `session_id` check; `setup --remove-hooks` removes Antigravity, Claude Code, Cursor, and Codex CLI hooks idempotently; `scripts/e2e_lifecycle.py --strict` verifies Phase 8 and multi-IDE hooks on every run.

## D-0015 — Track 3 multi-ecosystem skeleton/fidelity tuning and `v1.0.0` contract freeze

- Date: 2026-12-11
- Status: accepted
- Decision: Tune `compress/skeleton.py` (`FAILURE_ANCHOR_RES`) and `compress/fidelity.py` (`_CLASS_RE`, `_IGNORED_CODE_RE`, `_RUST_TEST_RE`, `_ERR_CODE_RE`) for real-world Python/pytest, Rust/Cargo, JS/TS/pnpm/Vitest, Go, and CI runner logs while filtering benign tokens (`ERROR_COUNT = 0`, `SHA256`, `PY312`, `PEP561`, `ES2022`, `test_ValueError`). Freeze the `1.x` contracts in `docs/CONTRACTS.md` and lock them via `tests/test_contracts.py` (covering `SessionState` schema `version: 1`, zero-network `status_report()`, the 25-tool / 5-resource / 1-prompt MCP surface, `last_hook.json` `schema_version: 1`, and AST-verified `D5` isolation + pure-stdlib top-level imports in `hooks.py` and `filtering.py`).
- Rationale: Real-world build/test logs span multiple ecosystems beyond the initial 12 Python exceptions, and locking external machine contracts in executable tests prevents accidental breaking changes across `1.x` releases without adding runtime dependencies or violating `D-0007`.
- Consequences: Future `1.x` changes to `SESSION_STATE.json`, `status --json`, MCP tool/resource/prompt registries, or `last_hook.json` must be additive-only or update the frozen contract explicitly; `tests/test_contracts.py` enforces `D5` module boundaries and pure-stdlib fast-path imports on every CI run.

## D-0016 — Zero-click warm context, fast-path shell offload, worktree sharing & observability (`v1.1.0`–`v1.3.1`, Cycles 1–6)

- Date: 2026-12-12
- Status: accepted
- Decision: Keep `SessionStart`/`Stop`/`PreToolUse` and `ai-wrap run` 100% deterministic and pure-stdlib (`warm_context.json`, `[Lstart-Lend]` hotness repomap, template failure folding, split `allow`/`ask` shell guard with Windows `.ps1`/`.bat` stripping and multi-ecosystem runner coverage), share `telemetry.db` and schema-v3 `semantic_cache.db` (`related_files`/`file_hashes`) across linked git worktrees while isolating per-worktree state, and surface additive `status_report()` observability across MCP App, VS Code webview, and `/dashboard`.
- Rationale: Eliminates cold-start re-read storms and native shell bypasses in `<50ms` without 3B cold-load latency, preserves `D5` / `D-0007` / `1.x` frozen contracts, and keeps worktree savings attributed to the main repo.
- Consequences: `hooks.py`, `filtering.py`, `captures.py`, and `shell_runner.py` remain top-level pure-stdlib; `status_report()` remains 0-network / 0-GPU-subprocess and additive-only.

## D-0017 — PR-only merge workflow and `main` branch protection

- Date: 2026-12-12
- Status: accepted
- Decision: Route all changes (features, docs, releases) through isolated worktrees and GitHub PRs targeting protected `main` (`enforce_admins: true`, linear history, all 7 CI checks required) instead of committing or pushing directly to `main`.
- Rationale: Guarantees cross-OS (`ubuntu`, `macos`, `windows`) CI, contract locks, and user review gate every change before landing on `main`.
- Consequences: Post-release handoff refreshes on local `main` must either fold into the next branch or land via PR.
