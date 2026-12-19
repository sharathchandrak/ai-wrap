# Architecture — ai-wrap

> Stack preset: `python` · Updated for `v1.4.3` — Spine A (Phases A1–A3), Spine B (`AGENTS.md` opt-in shim, automated VS Code `.vsix` CI/release pipeline, `scripts/bump_version.py` version lockstep), `v0.9.1`/`v0.9.2` polish, Track 2 multi-IDE hooks + `openai_compat` E2E, Track 3 compression tuning + `1.x` contract freeze (`docs/CONTRACTS.md`), editable MCP App handoff chat-staging, `v1.0.1` Tier 0 savings + Switch/Cooldown UX, `v1.1.0`–`v1.1.1` Cycle 1 & Cycle 2 (warm mid-feature context, `[Lstart-Lend]` hotness repomap, `<50ms` `ai-wrap run`, volatile template folding, opt-in `PreToolUse` shell guard with Antigravity `decision="allow"` passthrough, `scripts/bench_v1_1.py`), `v1.2.0` Cycle 3 & Cycle 4 (worktree-shared telemetry/cache, durable file-scoped Q&A cache v3, anti-starvation repomap, clean-HEAD warm context), `v1.3.0`–`v1.3.1` Cycle 5 & Cycle 6 (observability projections + 3-surface UI polish, PowerShell/multi-ecosystem tuning, warning dedup), `v1.4.0` Cycle 7 & Track 1 (deterministic `.ai-context/archive/` + all-OS standalone Homebrew/WinGet bundles), `v1.4.1` Cycle 8 (non-Python polyglot dogfooding fixes), `v1.4.2` Cycle 9 (depth-2 monorepo detection, workspace `PreToolUse`/runner labels, clean-tree `watched_files` staleness, `@cloud` failover, disabled-embeddings CLI hint, and `usage --include-local`), and `v1.4.3` polish (`tier0` failure-compression telemetry attribution and `init --stack` JS/TS/Py aliases).
> Human-owned: ai-wrap never overwrites this file after init. Keep it current —
> every AI agent (any IDE, any provider) reads this first.

## Purpose

`ai-wrap` is a local-first AI development workflow orchestration layer that keeps project
state provider-agnostic in git-tracked `.ai-context/`, offloads diff and build-log
compression to local Ollama models, exposes repo context and local tools to IDEs over a
zero-cloud MCP stdio server, and optionally provides a loopback OpenAI-compatible failover
proxy (`ai-wrap[proxy]`) for API-key workloads.

## Directory Layout

```text
ai-wrap/
├── pyproject.toml                 # uv/hatchling metadata; core (4 deps) + optional [proxy] extra
├── docs/adr-001-unified-architecture.md
├── docs/CONTRACTS.md              # Frozen 1.x machine contracts (SESSION_STATE, status --json, 25-tool MCP, hooks)
├── docs/ROADMAP.md                # Shipped milestones + queued incremental tracks
├── docs/designs/                  # RFCs: verifiable-local-offload.md, phase-a1..a3-*, spine-b-*, v1.1-zero-click-context-engine.md
├── .github/workflows/             # Node 24 CI matrix (ruff check/format, pytest, .vsix ZIP verify) + release.yml (build, test, publish and dry-run jobs) and testpypi-rehearsal.yml
├── src/aiorch/
│   ├── cli.py / cli_monitors.py   # Typer CLI (`ai-wrap`, `--version`/`-V`, `handoff update` list flags) + monitors & `models runtime`
│   ├── entrypoint.py              # Fast-path dispatcher (routes `hook-event` & `run` before importing heavy CLI deps)
│   ├── hooks.py                   # Pure-stdlib SessionStart/Stop/PreToolUse hooks (Antigravity, Claude, Cursor, Codex; no pydantic/httpx/typer/rich)
│   ├── config.py                  # Global/repo TOML loading, validation, atomic writes, preset & `[setup].shell_guard` patching
│   ├── status.py                  # Shared status/ROI aggregation for MCP get_status & /api/status
│   ├── state/                     # .ai-context/ schema, gitinfo (D9), store, brief, tier0, repomap, warm_context, context_budget, archive, ide_sync
│   ├── compress/                  # Deterministic-first offload (see pipeline below)
│   │   ├── filtering.py           #   pure-stdlib: noise/secret filter, scrub_secrets, strip_ansi, normalize_path, truncate_log, shared_context_root, read_git_head_sha, warm_head_matches, hash_repo_file
│   │   ├── captures.py            #   pure-stdlib bounded (500KB) scrubbed raw-capture store under .ai-context/local/logs/captures/
│   │   ├── shell_runner.py        #   pure-stdlib <50ms `ai-wrap run -- <cmd>` wrapper + SQLite v3 telemetry (`kind="shell"`)
│   │   ├── skeleton.py            #   deterministic diff/log skeletons (failure-anchor clusters, volatile template folding, line-range labels)
│   │   ├── fidelity.py            #   deterministic overlay validators (path grounding, error signatures, polarity)
│   │   ├── schemas.py / service.py#   Pydantic overlay schemas, budget trim, CompressionOutcome + run_hybrid_overlay
│   │   └── backend.py / ollama_client.py / *_compressor.py  # LocalRuntime protocol, OllamaClient, OpenAICompatBackend
│   ├── cache/                     # Zero-dep SQLite Q&A cache (schema v3: durable related_files hashing, soft-stale hints, model/dim/prefix partitioned)
│   ├── telemetry/                 # SQLite WAL (schema v3): repo request_log/compression_runs/savings_daily + cloud-only global quotas; usage.py, history.py
│   ├── mcp/                       # Zero-dep JSON-RPC 2.0 stdio server (25 tools: 18 model-facing + 7 app-only, 5 resources, 1 prompt) + assets/status_app.html
│   ├── system/                    # Hardware probe, recommender, doctor, setup, IDE wiring, on-demand 2s models registry (models.py)
│   ├── router/                    # Heuristic + @tag + resident-aware 6 GB VRAM triage (for [proxy])
│   └── proxy/                     # Optional FastAPI localhost proxy, OpenAI + Anthropic /v1/messages ingress, dashboard
├── scripts/                       # Bootstrap installers (install.sh, install.ps1), build_binary.py, gen_manifests.py, e2e_lifecycle.py, bench_v1_1.py
├── Formula/                       # Homebrew formula (Formula/ai-wrap.rb) updated on release tags
├── packaging/winget/              # WinGet 1.10.0 portable zip packaging guide & manifest automation docs
├── ui/mcp-app/                    # TypeScript/esbuild source for pre-bundled ui://ai-wrap/status.html
├── extensions/vscode/             # VS Code dashboard/status-bar extension + Marketplace assets & .vsix packaging
├── plugins/antigravity/           # Antigravity plugin bundle (MCP, rules, workflow skill)
└── tests/                         # 100% offline pytest suite (httpx.MockTransport + TestClient)
```

## Deterministic-First Offload Pipeline (Phase A1)

```text
 diff / log / Tier 0 output
        |
        v
 strip_ansi -> scrub_secrets -> noise/secret-file exclusion (both a/ and b/ paths)
        |
        +--> capture (<=500KB, 0600 on POSIX)  .ai-context/local/logs/captures/*.log  (initialized repos only)
        |
        v
 deterministic skeleton (diff: files + hunks; log: failure-anchor clusters)  --> always emitted
        |
        |  raw_est_tokens < min_llm_tokens (250) or --deterministic ?  --yes--> skeleton only
        v no
 Ollama overlay (single attempt, never raises)  --offline--> skeleton + "local LLM unavailable" note
        |
        v
 fidelity gate (BEFORE budget trim): path grounding / error-signature retention /
                exit-code polarity / net token reduction   --fail--> skeleton at full budget (fail closed)
        |
        v pass
 shared budget trim (~55% skeleton / ~45% overlay of cfg.budget_tokens)
        |
        v
 compression_runs row (mode, fidelity_status, raw/emitted/net tokens)  [SQLite schema v3]
```

Implementation status: **Phase A1 implemented** (`docs/designs/phase-a1-deterministic-offload.md`; Spine A Phases A1–A3 and Spine B complete as of `v0.9.0`). Wired into `compress diff|log` (`--deterministic`), `handoff generate`, `resume --distill`, `ai-wrap check` / MCP `run_tier0` (failure skeleton + single capture + `capture_path`), and MCP `compress_diff|compress_log` (`deterministic` arg).

**Local state added by Phase A1:** `compression_runs` schema v3 (additive `NOT NULL DEFAULT` columns `mode`, `fidelity_status`, `raw_est_tokens`, `emitted_est_tokens`, `net_tokens_saved`, `fidelity_warning`; lock-guarded `BEGIN IMMEDIATE` migration, rollback-safe to v0.8.5); `ai-wrap history prune` also clears `savings_daily` and `.ai-context/local/logs/captures/` (never `hooks.log`), and `--metrics-only` preserves `handoff_checkpoints`; `AI_WRAP_NO_TELEMETRY=1` suppresses metric, capture, and cache-hit writes during test/smoke runs; pure-stdlib hooks write a non-clobbering dual-slot receipt `.ai-context/local/last_hook.json` (`session_start`, `stop`).

## Telemetry, Cache & Model Controls (Phase A2)

```text
  status_report() [0 network / 0 GPU subprocesses]
    ├── telemetry/db.py:collect_repo_metrics() --> offload.repo (Tokens Kept Out of Cloud, compression_by_kind, cache counts)
    ├── telemetry/usage.py (local excluded)    --> offload.global (Tracked Cloud 24h | "Not tracked")
    ├── legacy projection                      --> roi (all 7 numeric keys preserved)
    ├── state/store.py + warm_context + hook   --> handoff (objective, next, branch/head, guardrails, working set, issues, hook_receipt, warm_context)
    ├── state/context_budget.py + config.toml  --> context_budget (warnings, warning_details, largest_items) + setup.shell_guard
    └── config.toml + resolve_ollama_url()     --> models (active_profile, router, coder, heavy, embed_model)

  On-Demand Model Control (CLI `ai-wrap models [set]` + MCP `app_probe_models` / `app_set_models`)
    └── system/models.py (2s timeout, /api/ps short-circuit)
          ├── config.toml updated via thread lock + bounded file_lock (preserving global default_profile)
          └── cache/semantic.py (schema v3: related_files/file_hashes + partitioned by (namespace, head_sha, model, dim, prefix_scheme))
```

Implementation status: **Phase A2 implemented** (`docs/designs/phase-a2-telemetry-ui-controls.md`). Three-surface UI updates (Antigravity MCP App in-DOM chip pickers + `#handoff-drawer`, VS Code native `<select>` pickers + non-clobbering poll isolation + `kept local` bar, Proxy `/dashboard` per-request nonced HTTP CSP + `Cache-Control: no-store`).

## Local Runtime Abstraction & Split Embeddings (Phase A3)

```text
  ~/.ai-wrap/config.toml [local_runtime] (CLI/TOML-only writes via save_local_runtime + file_lock)
    ├── backend = "ollama" | "openai_compat" | "none"   -> compress/service.make_runtime() + proxy/factory
    └── embed_backend = "same" | "ollama" | "openai_compat" | "disabled"  -> cache/semantic + make_embed_runtime()
          |
          +--> compress/backend.py: LocalRuntime protocol + OpenAICompatBackend (G2/G3 streaming, /v1/embeddings)
          +--> status_report() [0-network]: models.capabilities -> capability-gated MCP App / VS Code / CLI
```

Implementation status: **Phase A3 (Spine A complete)** (`docs/designs/phase-a3-openai-compat-runtime.md`, ADR `D-0012`). Supports Ollama (default), external `llama-server` / OpenAI-compatible HTTP runtimes (`OpenAICompatBackend`), deterministic `backend = "none"` mode, split embedding endpoints (without token leakage), and capability-gated controls across Antigravity MCP App, VS Code extension, proxy `/dashboard`, `doctor`, and `ai-wrap models runtime`.

## Distribution, `AGENTS.md` Interop & `v0.9.x` Polish (Spine B+)

- **Opt-in `AGENTS.md` shim (`D-0013`):** `SHIM_TARGETS["agents"] = "AGENTS.md"` in `state/ide_sync.py` (excluded from `DEFAULT_TARGETS`; enabled via `ai-wrap sync-ide --target agents` or `--all` and MCP `sync_ide`), `.git/info/exclude` registration, `<!-- ai-wrap:managed -->` guard refusing unmanaged overwrites without `--force`, `context_budget` accounting (`ide_shim:agents`), and `("AGENTS.md", False)` in `hooks.py:_SHIM_CANDIDATES` for pure-stdlib stop-hook refresh.
- **Automated `.vsix` CI & release pipeline:** `extensions/vscode/` ships MIT `LICENSE`, 128×128 RGBA `media/icon.png`, recursive `.vscodeignore` globs (`**/*.ts`, `**/*.map`, `**/*.vsix`), and Marketplace metadata (`publisher = "ai-wrap"`). `.github/workflows/ci.yml` (`node-checks`, Node `22`) rebuilds the MCP App and fails when the committed `src/aiorch/mcp/assets/status_app.html` differs from the rebuild, then type-checks and packages the extension with `npx --no-install vsce package --no-dependencies` and Python `zipfile` integrity checks; `package-verify` also lints the workflows (`actionlint`, `zizmor`). `@vscode/vsce` and `ovsx` are exact `devDependencies` of `extensions/vscode`, installed with `npm ci --ignore-scripts` and run with `npx --no-install` (build) or `node` (publish). `.github/workflows/release.yml` (job split, environments and dry run: see "Release & Distribution Pipeline" below) pins every action by commit, sets top-level `permissions: { contents: read }`, checks every version field with `scripts/bump_version.py check`, and publishes to PyPI, the VS Code Marketplace (`VSCE_PAT`) and Open VSX (`OVSX_PAT`) only from approval-gated environments, with `--skip-duplicate`.
- **3-surface Handoff card details & CLI/setup parity (`v0.9.1`–`v0.9.2`):** `_build_handoff()` projects `branch`, `head_sha`, `guardrails`, `active_working_set`, and `known_issues` into collapsible `<details>` drawers across MCP App, VS Code webview, and `/dashboard`. CLI adds `--version`/`-V`, `handoff update --guardrail`/`--working-set`/`--issue` (`--clear-*`), `doctor` Antigravity plugin version drift detection, non-repo `setup` workspace prompt/write guards (`[y/N]` outside git repos), and base completion model filtering (`starcoder*`, `santacoder*`, `-Base`) in `recommender.py`.
- **Multi-IDE lifecycle hooks & `openai_compat` E2E (`Track 2`, `D-0014`):** `hooks.py` (`--format auto|antigravity|claude|cursor|codex`), `probe.py` (`codex` detection respecting `$CODEX_HOME`), `ide_wire.py` (`wire_cursor_hooks`, `wire_codex_hooks`, `supports_mcp_wiring`), and `wizard.py` (`setup` / `--remove-hooks`) wire deterministic `SessionStart`/`Stop` handoff hooks across Antigravity, Claude Code, Cursor (`~/.cursor/hooks.json`, `loop_count` guard), and Codex CLI (`~/.codex/hooks.json`, hooks-only); OpenCode stays on the opt-in `AGENTS.md` shim. `scripts/e2e_lifecycle.py` includes Phase 8 (stdlib loopback single-slot `openai_compat` chat + split multi-model embeddings + Cursor/Codex hook checks in default `--strict` runs) and optional Phase 9 (`--live-openai-compat <url>` / `--live-embed-url <url>`).

- **Multi-ecosystem compression tuning & `1.x` contract freeze (`Track 3`, `D-0015`):** Expanded `compress/skeleton.py` (`FAILURE_ANCHOR_RES`) and `compress/fidelity.py` (`extract_error_signatures`, `_IGNORED_CODE_RE`) across pytest, Rust/Cargo, JS/TS/pnpm/Vitest, Go, and CI annotations while filtering false positives (`SHA256`, `PY312`, `PEP561`, `ES2022`, `test_ValueError`). Published [`docs/CONTRACTS.md`](docs/CONTRACTS.md) and executable locks in `tests/test_contracts.py` (including AST-verified `D5` isolation and pure-stdlib top-level imports in `hooks.py` and `filtering.py`).

- **Zero-click warm resume, `[Lstart-Lend]` repo map & capture-safe Tier 0 (`v1.1` Cycle 1):** `state/repomap.py` unions untracked files (`gitinfo.changed_files`), ranks symbols by hotness (`active_working_set`, dirty/untracked, `gitinfo.recent_touched_files`, clean, tests), and appends `[Lstart-Lend]` / `[Lline]` coordinates plus `build_hot_symbols_snippet()`. `state/warm_context.py` atomically writes `.ai-context/local/warm_context.json` (zero-LLM diff skeleton, hot symbols, dirty `mtime_ns`/`size` fingerprints, read-only HEAD-valid Q&A topics) on `save_state()`, `Stop` drift, and `run_check()`. Pure-stdlib `hooks.py` injects `_WARM_CHAR_CAP=2800` alongside `_BRIEF_CHAR_CAP=3200` (with `<2ms` `os.stat` staleness checks and rich `last_verification` `capture_path`/`excerpt`), while `ide_sync.py` / `brief.py` enable `include_warm=True` (`+1200` chars) for `.clinerules/ai-wrap.md` and interactive `resume`. `state/tier0.py` collapses oversized passes (`> 60` lines or `> 400` tokens) to `<= 50` tokens only when `write_capture()` succeeds (falling back to `truncate_log()` when `capture_path is None`), records `capture_path`/`excerpt` in `last_verification`, and refreshes `warm_context.json` fail-open.

- **Pure-stdlib `ai-wrap run`, template folding & split-approval `PreToolUse` guard (`v1.1` Cycle 2):** `compress/captures.py` is decoupled to pure stdlib (zero `state`/`telemetry`/`pydantic` imports) and paired with `compress/shell_runner.py` (`entrypoint.py` `run` fast path, zero `pydantic`/`typer`/`rich`/`httpx` imports). `run_shell_cli()` passes through small output (`<= 60` lines and `<= 400` tokens) verbatim, collapses capture-backed noisy test/lint passes, emits `build_diff_skeleton` for `git diff` and `build_log_skeleton` for failures/logs, and records `kind="shell"` savings in SQLite v3. `compress/skeleton.py` folds repeated failure clusters across volatile tokens (`<TS>`, `<UUID>`, `<HEX>`, `<DUR>`) while keeping `file:line`, exception types, and first exemplars verbatim with up to `10` extra line coordinates. Pure-stdlib `hooks.py` adds opt-in `hook-event pre-tool` (`allow` + `overwrite` for safe read-only `git diff|log|status`/`ruff check`/`ruff format --check`, `ask` + `overwrite` for allowlisted test runners, explicit `{"decision": "allow"}` without `overwrite` for Antigravity passthrough vs `{}` for Claude on metacharacters/banned flags/non-shell tools/fail-open errors, zero `last_hook.json` writes), persisted via `[setup].shell_guard` (`config.py`, `ide_wire.py`, `wizard.py`, `setup --shell-guard/--no-shell-guard`). `scripts/bench_v1_1.py` verifies all Cycle 1 + Cycle 2 guarantees offline (`--strict`, `--json`).

- **Lockstep version fields:** `scripts/bump_version.py set|check` covers 13 fields in 11 files: `pyproject.toml`, `src/aiorch/__init__.py`, `plugins/antigravity/plugin.json`, `src/aiorch/plugins/antigravity/plugin.json`, `extensions/vscode/package.json`, `ui/mcp-app/package.json`, `ui/mcp-app/src/app.ts`, the rebuilt `src/aiorch/mcp/assets/status_app.html`, `uv.lock` (the `ai-wrap` package), and the two `package-lock.json` roots (`extensions/vscode`, `ui/mcp-app`; top-level `version` and `packages[""].version`). `Formula/` and the WinGet manifests are generated at release time. `tests/test_packaging.py` reads the fields through the script. See `docs/ROADMAP.md` for upcoming tracks.
- **Worktree-shared vs per-worktree `.ai-context/local/` (`Cycle 3`):** Pure-stdlib zero-subprocess `shared_context_root()` in `compress/filtering.py` inspects `.git` (`gitdir:` + `commondir` -> parent `.git`) so linked git worktrees share the main repo's `telemetry.db` and `semantic_cache.db` (`telemetry/db.py`, `cache/semantic.py`, `compress/shell_runner.py`, `hooks._read_last_verification`, `warm_context._read_cached_qa_topics`) while keeping `warm_context.json`, `logs/captures/`, `last_hook.json`, and `state.lock` per worktree (and bailing out safely on submodules, bare repos, and uninitialized mains).
- **Durable file-scoped Q&A cache, anti-starvation repomap & clean-HEAD warm context (`Cycle 4`):** `cache/semantic.py` bumps `semantic_cache.db` to schema v3 (`related_files`, `file_hashes`) with pure-stdlib SHA-256 content checks (`filtering.hash_repo_file`, `normalize_related_files`) and `gitinfo.changed_files_between` fallback so file-scoped answers stay fresh across unrelated commits/worktrees and surface soft-stale hints (`stale`, `stale_reason`, `changed_files`, `stale_hint`, `include_stale=False` / `--fresh-only`, `cache store --file` / MCP `related_files`) instead of hard HEAD expiry; `state/repomap.py` prioritizes public symbols (`export`, Go capitalized, Rust `pub`/`impl`, non-`_` Python) and caps per-file symbol lines (expanding `ai-wrap` from `2/92` to `25+/92` files in 1,200 tokens); `state/warm_context.py` falls back to recent 5 commits' touched files (prod before tests) when working tree & working set have no eligible source symbols, evaluates durable Q&A topics, suppresses empty stale banners, and `hooks.py`/`brief.py` use pure-stdlib `filtering.read_git_head_sha()` so D9 `.ai-context/`-only commits never trigger false stale warnings.
- **Observability projections & 3-surface UI polish (`Cycle 5`):** `status_report()` (`status.py`, `telemetry/db.py`, `state/warm_context.py`, `state/context_budget.py`) adds 0-network `setup.shell_guard`, `handoff.warm_context`, `offload.repo.compression_by_kind` (`shell`/`tier0`/`diff`/`log`), `offload.repo.cache`, and `context_budget.{warnings, warning_details, largest_items}` (with `shim_large` checks) across MCP App (`status_app.html`), VS Code webview/status bar, and `/dashboard`, plus PR #1 UI fixes (`.hidden` specificity, `formatDurationMs()`, `not_applicable` filtering, collapsed inactive presets).
- **Live dogfood tuning (`Cycle 6`, `v1.3.1`):** Pure-stdlib `hooks.py` adds `.ps1`/`.bat` stripping (`_strip_win_ext`) and multi-ecosystem `PreToolUse` classification (`npm`/`pnpm`/`cargo`/`go`/`tsc`/`jest`/`mypy`/`pyright`/`python -m`/`uv run mypy|pyright`); `compress/shell_runner.py` expands test/lint runner labels and noisy-pass summary matching; `state/brief.py` surfaces live branch divergence (`Live branch: ...`); `state/ide_sync.py` refreshes `warm_context.json` before rendering `.clinerules/ai-wrap.md`; and all three UIs suppress duplicate `[target]` prefixes in context warning items.
- **Deterministic context archival (`Cycle 7`):** `state/archive.py` + `ai-wrap context archive` (`cli_monitors.py`) move older `DECISIONS.md` entries (`keep=8`) and `completed_steps` (`keep=15`) into `.ai-context/archive/` while scanning active + archived IDs in `next_decision_id()` (`mcp/tools.py`).
- **Homebrew & Winget standalone bundles (`Track 1`):** `scripts/build_binary.py` builds/smoke-tests PyInstaller `--onedir` core archives (`windows-x64`, `macos-arm64`, `linux-x64`); `scripts/gen_manifests.py` emits `Formula/ai-wrap.rb` and WinGet `1.10.0` manifests; `ide_wire.py` and `hooks.py` guard `getattr(sys, "frozen", False)` so frozen executables self-wire without `uv`/`python -m`.
- **IDE refresh & non-destructive handoff lists (`v1.4` polish):** `setup --refresh-ide` (`wizard.py`, recommended by `doctor` plugin-drift checks) refreshes IDE MCP/hooks/Antigravity plugin without probing Ollama or overwriting custom models, and `handoff update --add-guardrail`/`--add-issue` (`cli.py`) append deduplicated items without clobbering existing entries.

## Fast-Path & Worktree Storage Topology (`v1.1`–`v1.4`)

```text
  IDE hook / CLI fast-path (zero typer/pydantic/httpx/rich imports)
    ├── `ai-wrap hook-event session-start|stop|pre-tool` --> hooks.py
    └── `ai-wrap run -- <cmd>` -------------------------> shell_runner.py + captures.py

  filtering.shared_context_root(repo)
    ├── Main repo `.ai-context/local/` (shared across linked git worktrees)
    │     ├── telemetry.db       (compression_runs, request_log, savings_daily, runtime_state)
    │     └── semantic_cache.db  (schema v3: related_files + file_hashes durable Q&A)
    └── Per-worktree `.ai-context/local/` (isolated per worktree)
          ├── warm_context.json  (diff_skeleton, hot_symbols, dirty_files, cached_qa_topics)
          ├── logs/captures/     (<=500 KB scrubbed captures)
          └── last_hook.json     (schema_version: 1, session_start/stop slots)
```

## Release & Distribution Pipeline (`v1.4+`)

```text
  release.yml triggers: GitHub Release published | Run workflow (dry run) | pull request touching release tooling

  build-side jobs (read-only; run on every trigger)
    build ------- resolve version (bump_version.py resolve), check 13 version fields, uv build, wheel/sdist check
    test -------- ruff, format, validate, pytest on the release commit
    binaries ---- matrix windows-x64, macos-arm64, linux-x64 (`build_binary.py`, locked PyInstaller)   needs: build
    vsix-build -- npm ci --ignore-scripts, typecheck, compile, vsce package, .vsix check               needs: build
    manifests --- `gen_manifests.py` -> WinGet 1.10.0 + `Formula/ai-wrap.rb` zip                       needs: build, binaries

  publish-side jobs (a prerelease runs none of them; each waits only for what it publishes)
    pypi-publish ---- Release, not a prerelease; needs: build, test; environment `pypi`; id-token: write; skip-existing
    vsix-publish ---- Release, not a prerelease; needs: build, test, vsix-build; environment `vsix-publish`; the only job with VSCE_PAT / OVSX_PAT
    release-assets -- Release, not a prerelease; needs: all five build-side jobs; contents: write; no checkout; gh release upload --clobber
```

A pull request, "Run workflow" run or prerelease only executes the five build-side jobs, so a publish job is never started and no environment or secret is involved. Publishing runs only for a published, non-prerelease Release and waits for approval of the `pypi` and `vsix-publish` environments; a slow or failed standalone build delays only `release-assets`. `.github/workflows/testpypi-rehearsal.yml` is a manual rehearsal of the PyPI publish step against test.pypi.org (environment `testpypi`). Decision `D-0021`.

## Conventions

- **Python `>= 3.12`** with `from __future__ import annotations`, Ruff (`E,F,I,UP,B,C90`, line-length `120`), and PEP 561 `py.typed`.
- **Offline, host-isolated tests:** `tests/` never hits the network, Ollama, or real `~/.ai-wrap/`. HTTP goes through `httpx.MockTransport` (a convention; there is no socket guard). `tests/conftest.py` gives every test a private cwd, home directory and git config and drops inherited `GIT_*`, `AI_WRAP_*` and `*_API_KEY` variables (`isolated_host_environment`, `isolated_global_home`; `user_home` for tests that write under `~`).
- **Windows-first safety:** Always close `NamedTemporaryFile` before `os.replace`, write git hooks with `newline="\n"`, and force UTF-8/`\n` on stdio frames.

## Deterministic Checks (Zero-Token Local Verification)

Run these before/after any AI-assisted change. They cost zero tokens and catch
what models miss:

- **Lint & Complexity:** `uv run ruff check .`
- **Formatting:** `uv run ruff format --check src tests`
- **Tests:** `uv run pytest`
- **Context Integrity:** `uv run ai-wrap validate`

## Non-Negotiable Constraints

- **D5 Subscription Boundary:** `state/`, `compress/`, `cache/`, `mcp/`, `telemetry/`, `system/`, and `hooks.py` must **never** import from `proxy/` or `router/`, and must never require cloud API keys.
- **D9 Fixed Point:** `.ai-context/`-only commits are excluded from staleness checks (`:(exclude).ai-context/`).
- **`.ai-context/local/`** is machine-local runtime state (SQLite telemetry, caches, logs) and must never be committed.
- **Metadata-only telemetry:** SQLite tables never store prompts, message payloads, diffs, or API keys.
- **Human ownership:** `ARCHITECTURE.md`, `DECISIONS.md`, and human-owned fields of `SESSION_STATE.json` are never silently overwritten.
- **Practical viability (D-0007):** Every feature must pass a no-nonsense developer viability check — passive/zero-token observability (no fragile IDE-internal scraping or token-burning agent bookkeeping), no double-entry busywork, and clear daily-driver value.

## State & Handoff Protocol

1. **Session start:** run `ai-wrap status` (or MCP `get_handoff` / `get_architecture` / `get_decisions`).
2. **During work:** log significant choices in `.ai-context/DECISIONS.md` (append-only, or MCP `record_decision`).
3. **Checkpoint:** run `ai-wrap handoff update` (or MCP `update_handoff`) — refreshes git facts, appends new commits, and re-renders `HANDOFF.md`. Never edit `(auto)` sections by hand.
4. **Switching IDE/provider:** hand the incoming agent `.ai-context/HANDOFF.md`, `.ai-context/ARCHITECTURE.md`, and `.ai-context/DECISIONS.md` (or MCP prompt `handoff_brief`).
