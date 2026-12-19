# Changelog

All notable changes to `ai-wrap` are documented in this file.

## [Unreleased]

### Changed
- **Release workflow (`.github/workflows/release.yml`):** separate build and publish jobs, tests run on the release commit, approval-gated publishing environments (`pypi`, `vsix-publish`), prereleases run the build jobs only and publish or attach nothing, each publishing channel waits only for the builds it publishes, an empty publishing token fails the job, and "Run workflow" runs a dry run that builds and checks everything without publishing.
- **Pinned release tooling:** every GitHub Action is pinned by commit, the VS Code publishing tools (`@vscode/vsce`, `ovsx`) are locked `devDependencies`, PyInstaller and the workflow linters are locked dependency groups, `uv build` uses build constraints, and CI lints the workflows (`actionlint`, `zizmor`) and checks that the committed MCP App build is current. Dependabot tracks the actions.
- **`scripts/bump_version.py`:** sets and checks every lockstep version field (lockfiles included); `tests/test_packaging.py` reads the fields through it. The two `package-lock.json` roots now carry the release version. A file it cannot read (not UTF-8, a byte order mark, broken JSON or TOML) gives one plain `error:` line naming the file.
- **Standalone archives:** `.zip` and `.tar.gz` bundles have stable file metadata (timestamps from `SOURCE_DATE_EPOCH`, no owner names).
- **Standalone binary `serve` hint:** now points to `uvx --from 'ai-wrap[proxy]' ai-wrap serve`, since the binary cannot install the proxy dependencies.
- **VS Code dashboard webview:** declares no local resource roots; `@types/vscode` follows the declared engine range (`~1.90.0`).
- **Optional TestPyPI rehearsal workflow (`testpypi-rehearsal.yml`):** manual run of the PyPI publishing step against test.pypi.org.
- **Test-suite isolation (`tests/conftest.py`, `tests/test_suite_isolation.py`):** tests run with a private working directory, home directory and git configuration, independent of the developer's git config, environment and the directory pytest starts in.

## [1.4.3] — 2026-12-13

### Fixed
- **Tier 0 failure compression telemetry attribution (`PR #18`, `src/aiorch/compress/service.py`, `compress/log_compressor.py`, `state/tier0.py`):** Thread `telemetry_kind` (`"log" | "tier0"`) into `run_log_compression()` and pass `telemetry_kind="tier0"` from `tier0._compress_failure()`, so failing checks with `compress_on_fail=True` credit `offload.repo.compression_by_kind.tier0` instead of `log`.

### Changed
- **Non-Next JS/TS CLI stack aliases (`PR #18`, `src/aiorch/cli.py`):** Accept `--stack ts|js|node|typescript|py` in `ai-wrap init` (mapping cleanly to frozen `1.x` Contract 1 values `ts-next` / `python`) and include `generic` in invalid-stack guidance.
- **`1.4.3` release lockstep:** Bumped all 7 manifests + `uv.lock`, rebuilt `src/aiorch/mcp/assets/status_app.html` to `1.4.3`, and refreshed `.ai-context/HANDOFF.md`.

## [1.4.2] — 2026-12-13

### Added
- **Clean-tree warm-context file staleness tracking (`PR #15`, `src/aiorch/state/warm_context.py`, `src/aiorch/hooks.py`):** Persist `watched_files` stat fingerprints (`path`, `mtime_ns`, `size`) for clean tracked hot files in `warm_context.json` so post-`stop` edits trigger zero-subprocess stale detection in `SessionStart` and `warm_context_summary()` (while keeping snapshots without `watched_files` backward-compatible).
- **Local failover usage visibility (`PR #16`, `src/aiorch/telemetry/usage.py`, `src/aiorch/cli_monitors.py`):** Add opt-in `--include-local` (`usage_report(..., include_local=True)`) to fold repo-local HTTP 200 proxy failover traffic (`request_log`) into `totals`, `breakdown`, and `sources` while leaving cloud quota `windows` and `runaway_alerts` unchanged.

### Fixed
- **Depth-2 monorepo auto-detection & phantom ESLint avoidance (`PR #14`, `src/aiorch/state/store.py`, `src/aiorch/state/tier0.py`):** Scan bounded depth-2 subdirectories when no root Python/TS manifest exists (preserving root-manifest precedence), extend companion `Cargo.toml`/`go.mod` discovery to depth-2 workspace layouts, make `Stack.MIXED` `ts_lint` optional, and skip fallback `npx eslint .` unless a `lint` script or ESLint config/dependency is present.
- **`PreToolUse` workspace flag handling (`PR #14`, `src/aiorch/hooks.py`):** Skip leading npm/pnpm workspace/prefix flags (`-w`, `--workspace`, `--workspaces`, `--prefix`, `-C`, `--filter`) before inspecting `test`/`run` subcommands while still passing through `--watch`/`-w` after the subcommand.
- **Monorepo runner labels & `unittest` pass summaries (`PR #14`, `src/aiorch/compress/shell_runner.py`, `src/aiorch/state/tier0.py`):** Strip leading workspace flags in `_test_runner_label()` so `npm --workspace apps/web test` summarizes as `PASS npm test (...)`, and recognize `Ran N tests in ...` summaries for Python `unittest`.
- **`@cloud` proxy failover chain (`PR #15`, `src/aiorch/proxy/engine.py`):** Route `@cloud` overrides through `build_chain("cloud", ...)` after validating cloud availability so `@cloud` fails over across cloud providers and `local_fallback`, respects active cooldowns, and leaves explicit provider/model pins single-candidate.
- **Disabled-embeddings Q&A cache hint (`PR #16`, `src/aiorch/cli.py`):** Annotate `ai-wrap cache store` and `ai-wrap cache lookup` miss output with `(exact-match only; embeddings disabled)` when `resolve_embed_runtime(...)` returns `None`.

### Changed
- **`1.4.2` release lockstep:** Bumped all 7 manifests + `uv.lock` and rebuilt `src/aiorch/mcp/assets/status_app.html` to `1.4.2`.

## [1.4.1] — 2026-12-13

### Added
- **Setup refresh & non-destructive handoff flags (`PR #9`, `src/aiorch/cli.py`, `system/wizard.py`):** Added `ai-wrap setup --refresh-ide` (preserving custom model selections) and `ai-wrap handoff update --add-guardrail` / `--add-issue` (appending without overwriting existing entries).
- **Polyglot companion Tier 0 auto-detection (`PR #12`, `src/aiorch/state/tier0.py`):** Detect root or 1-level nested `Cargo.toml` (`rust_check`, `rust_test` with `--manifest-path`) and root `go.mod` (`go_vet`, `go_test`) alongside `package.json` / Python stacks in `detect_checks()`.

### Fixed
- **Windows Tier 0 `.cmd`/`.ps1` shim resolution (`PR #10`, `src/aiorch/state/tier0.py`):** Resolve `argv[0]` via `shutil.which(argv[0]) or argv[0]` inside `run_check()` so `npm`, `npx`, `pnpm`, `yarn`, and `bun` checks execute cleanly on Windows instead of failing with `WinError 2`.
- **`PreToolUse` shell guard `npx`/`pnpx`/`eslint` & watch-mode safety (`PR #10`, `src/aiorch/hooks.py`):** Allowlist `npx`/`pnpx` (with `--no`/`--no-install` only, delegating to `tsc`/`vitest`/`jest`/`eslint`/`pyright`) and direct `eslint` (rejecting `--fix*`, `--init`, `--stdin`, `--print-config`, `--watch`), and bail out on `--watch`/`-w`/`--watchAll`/`--ui` in `npm`/`pnpm` runners so watch invocations never hang under `ai-wrap run`.
- **`ai-wrap run` `npx`/`pnpx` collapse & Cargo pass summary priority (`PR #10`, `src/aiorch/compress/shell_runner.py`):** Recognize `npx`/`pnpx` test runners in `_test_runner_label()` for noisy-pass collapse, and prefer non-zero `test result: ok` lines over Cargo's `Finished ... profile` stderr tail in `_extract_pass_summary_line()`.
- **Intra-cluster volatile failure folding & head/tail clipping (`PR #11`, `src/aiorch/compress/skeleton.py`):** Fold runs of 3+ consecutive failure lines matching the same volatile-normalized template (`<TS>`, `<UUID>`, `<HEX>`, `<DUR>`) inside rendered clusters before clipping, and retain head+tail (preserving trailing assertions/stack traces) when clipping oversized single clusters.
- **D9 warm-context freshness across `.ai-context/`-only commits (`PR #11`, `src/aiorch/compress/filtering.py`, `hooks.py`, `state/warm_context.py`, `state/brief.py`):** Add pure-stdlib `warm_head_matches()` / `is_context_only_head_drift()` so committing `.ai-context/` updates no longer triggers false `[stale warm snapshot — verify lines]` warnings in `SessionStart`, `status`, or `build_handoff_prompt`.
- **IDE shim exclude ordering (`PR #12`, `src/aiorch/state/ide_sync.py`):** Register `.git/info/exclude` entries before rendering/writing IDE shims in `sync_ide_shims()` and `ensure_default_shims()` so `.clinerules/ai-wrap.md` does not capture untracked `?? .claude/` / `?? .cursor/` entries on first sync.
- **Polyglot `repomap.py` ranking & multi-line Rust signatures (`PR #12`, `src/aiorch/state/repomap.py`):** Join multi-line Rust `pub fn` signatures before clipping, and rank behavioral symbols (`class`, `function`, `fn`, `impl`, `trait`, `func`) ahead of type/struct declarations when capping per-file symbols in overview mode.
- **Tiny-log compression footer overhead (`PR #12`, `src/aiorch/compress/log_compressor.py`):** Skip writing capture files and footer links when `run_log_compression()` receives tiny logs (`<= 250` tokens and `<= 40` lines).

### Changed
- **`1.4.1` release lockstep:** Bumped all 7 manifests + `uv.lock` and rebuilt `src/aiorch/mcp/assets/status_app.html` to `1.4.1`.

## [1.4.0] — 2026-12-13

### Added
- **Cycle 7 deterministic context-budget archival (`PR #6`, `src/aiorch/state/archive.py`, `cli_monitors.py`, `context_budget.py`, `mcp/tools.py`):**
  - Added `ai-wrap context archive` (`--keep-decisions`, `--keep-steps`, `--decisions-only`, `--steps-only`, `--dry-run`, `--json`) moving older `## D-NNNN` decisions and `completed_steps` to `.ai-context/archive/` (`DECISIONS-archive.md`, `COMPLETED_STEPS.md`) while keeping active `D-NNNN` index bullets, custom sections, and cross-archive ID uniqueness (`next_decision_id()`).
  - Dogfooded on `ai-wrap` itself (`-4,847` tokens across `9` archived decisions and `43` completed steps; `0` context-budget warnings) and updated `handoff_large`/`decisions_large` warning hints to reference `ai-wrap context archive`.
- **Track 1 all-OS standalone bundles, Homebrew & WinGet manifests (`PR #7`, `scripts/build_binary.py`, `scripts/gen_manifests.py`, `Formula/ai-wrap.rb`, `packaging/winget/`, `.github/workflows/release.yml`):**
  - Added PyInstaller `--onedir` standalone core builder + smoke-tester (`windows-x64` `.zip`, `macos-arm64` `.tar.gz`, `linux-x64` `.tar.gz`, `.sha256` sidecars), pure-stdlib Homebrew & WinGet `1.10.0` (`sharathchandrak.ai-wrap`) manifest generator, baseline `Formula/ai-wrap.rb`, and `release.yml` `binaries` + `package-managers` jobs (GitHub Release uploads + optional `HOMEBREW_TAP_TOKEN` auto-sync).

### Fixed
- **Frozen-binary runtime safety (`PR #7`, `src/aiorch/system/ide_wire.py`, `src/aiorch/hooks.py`):** Added `getattr(sys, "frozen", False)` and `len(parents) > 2` guards in `resolve_mcp_command()`, `resolve_hook_command()`, and `_resolve_run_prefix()` so standalone Homebrew/WinGet binaries self-wire without `uv`, `uvx`, or `python -m`.

### Changed
- **Documentation, architecture & PR hygiene sync (`PR #5`, `PR #7`, `SECURITY.md`, `README.md`, `CONTRIBUTING.md`, `docs/`, `.ai-context/`):** Updated `SECURITY.md`, `README.md` (Homebrew/WinGet install + architecture diagram), `CONTRIBUTING.md` (standing PR docs/diagrams/handoff checklist), `docs/CONTRACTS.md`, `docs/ROADMAP.md`, `.ai-context/ARCHITECTURE.md` (`Release & Distribution Pipeline` diagram), `.ai-context/DECISIONS.md` (`D-0016`–`D-0018`), and `1.4.0` 7-manifest lockstep + rebuilt `src/aiorch/mcp/assets/status_app.html`.

## [1.3.1] — 2026-12-12

### Added
- **Cycle 6 live dogfood tuning (`PR #3`, `hooks.py`, `compress/shell_runner.py`, `state/brief.py`, `state/ide_sync.py`):**
  - Expanded pure-stdlib `PreToolUse` shell-guard classification (`hooks.py`) to strip `.ps1`/`.bat` alongside `.exe`/`.cmd` in `_strip_win_ext()`, classify `python -m` (`_classify_python`), `npm`/`pnpm` (`_classify_js_pkg_runner`), `cargo`, `go`, `tsc`, `jest`, `mypy`, `pyright`, and `uv run mypy|pyright` runners while keeping watch/banned flags unhandled.
  - Expanded `shell_runner.py` direct/compound test runners (`jest`, `tsc`, `mypy`, `pyright`, `eslint`, `biome`, `yarn`, `bun`, `npm`/`pnpm`/`yarn`/`bun run <script>`, `uv run`/`python -m` with `mypy`/`pyright`/`unittest`) and noisy-pass summary matching (`Test Suites:`, `Tests:`, `mypy` `Success: no issues found`, `tsc`/`pyright` `0 errors`, `cargo`/`eslint`/`go` `(cached)`).
  - Surfaced live branch divergence (`Live branch: <branch> (handoff recorded <state.branch>)`) in `state/brief.py`, and refreshed `warm_context.json` automatically before rendering `.clinerules/ai-wrap.md` in `state/ide_sync.py`.

### Fixed
- **Duplicate context warning prefix suppression (`PR #3`, `ui/mcp-app`, `extensions/vscode/src/dashboard.ts`, `proxy/dashboard.py`):** Avoided repeating `[target]` in rendered context warning items across all three UIs when `message` already contains the target path.

### Changed
- **`1.3.1` release lockstep:** Bumped all 7 manifests + `uv.lock` and rebuilt `src/aiorch/mcp/assets/status_app.html` to `1.3.1`.

## [1.3.0] — 2026-12-12

### Added
- **Cycle 5 additive observability projections (`status.py`, `state/warm_context.py`, `telemetry/db.py`, `state/context_budget.py`, `docs/CONTRACTS.md`, `tests/test_contracts.py`):** Added 0-network / 0-GPU-subprocess projections to `status_report()`: top-level `setup.shell_guard`; `handoff.warm_context` freshness metadata (`exists`, `stale`, `head_match`, `generated_at`, `hot_symbols_count`, `hot_symbols_chars`, `cached_qa_topics_count`, `dirty_files_count`); `offload.repo.compression_by_kind` across `shell`, `tier0`, `diff`, and `log`; `offload.repo.cache` durable counts (`entries`, `fresh_entries`, `scoped_entries`, `stale_entries`); and `context_budget` `warnings`, structured `warning_details`, `largest_items`, plus `shim_large` (`> 2000` tokens) checks.
- **Three-surface Cycle 5 UI polish (`ui/mcp-app`, `extensions/vscode`, `proxy/dashboard.py`):** Surfaced `Warm` freshness, `Shell guard: on|off`, per-kind compression chips, Q&A cache counts, and collapsible `Context warnings` / `largest_items` details across the Antigravity MCP App (`ui://ai-wrap/status.html`), VS Code webview & status-bar tooltip, and local proxy `/dashboard` while preserving zero `<select>`/`<datalist>` in `status_app.html`, zero `innerHTML` in `dashboard.ts`, and per-request nonced CSP on `/dashboard`.

### Fixed
- **UI layout & table readability (`PR #1`, `ui/mcp-app`, `extensions/vscode/src/dashboard.ts`, `proxy/dashboard.py`):** Moved `.hidden { display: none !important; }` after layout rules so custom cooldown inputs stay hidden until `Custom` is selected; suppressed internal `not_applicable` fidelity labels, added `formatDurationMs()` (`ms` / `s` / `m s`), compacted `raw→emittedt (-nett)` spans with `.nowrap` in Recent Compressions, and collapsed inactive `#preset-details` by default.

### Changed
- **`1.3.0` release lockstep & PR-only merge guardrail:** Bumped all 7 manifests + `uv.lock` and rebuilt `src/aiorch/mcp/assets/status_app.html` to `1.3.0`, and recorded the PR-only merge guardrail in `.ai-context/`.

## [1.2.0] — 2026-12-12

### Added
- **Worktree-shared telemetry & Q&A cache (`Cycle 3`, `compress/filtering.py`, `telemetry/db.py`, `cache/semantic.py`, `compress/shell_runner.py`, `hooks.py`, `state/warm_context.py`):** Added pure-stdlib zero-subprocess `shared_context_root()` so linked git worktrees automatically share the main repository's `telemetry.db` and `semantic_cache.db` (crediting Tier 0, `ai-wrap run`, compression savings, and cached Q&A to the main repo dashboard across worktree cleanup) while keeping `warm_context.json`, `logs/captures/`, and `last_hook.json` scoped per worktree and bailing out safely on submodules, bare repos, and uninitialized main repos.
- **Durable file-scoped Q&A cache & soft-stale hints (`Cycle 4`, `cache/semantic.py`, `compress/filtering.py`, `state/gitinfo.py`, `mcp/tools.py`, `cli.py`):** Upgraded `semantic_cache.db` to schema v3 (`related_files`, `file_hashes`) with pure-stdlib SHA-256 content checks (`hash_repo_file`, `normalize_related_files`) and `changed_files_between()` fallback so file-scoped answers stay fresh across unrelated commits and linked worktrees; changed files or unscoped old-HEAD entries return soft-stale matches (`stale`, `stale_reason`, `changed_files`, `stale_hint`, `--fresh-only` / `include_stale=False`, `cache store --file` / MCP `related_files`) with fresh-first priority and stale-only pruning.

### Fixed
- **`get_repo_map` starvation (`Cycle 4`, `state/repomap.py`):** Prioritized public symbols (`export` for JS/TS, capitalized `func`/`type` for Go, `pub`/`impl` for Rust, non-`_` for Python, with private fallback when no public symbols exist) and capped per-file symbol lines in overview mode (`4` lines for up to 4 non-test hot/working-set files, `2` lines otherwise), expanding `ai-wrap` coverage from `2/92` to `34/92` files in 1,200 tokens.
- **Clean-HEAD `warm_context.json` fallback & D9 false-stale banner (`Cycle 4`, `state/warm_context.py`, `hooks.py`, `state/brief.py`, `compress/filtering.py`):** Falls back to `recent_touched_files(root, n=5)` (production files ranked before tests) when working-set/dirty files yield no eligible source symbols, evaluates durable Q&A topics via read-only SQLite, suppresses empty stale banners, and checks `read_git_head_sha()` in `hooks.py`/`brief.py` so D9 `.ai-context/`-only commits do not trigger false stale warnings.

### Changed
- **`1.2.0` release lockstep:** Bumped all 7 manifests and rebuilt `src/aiorch/mcp/assets/status_app.html` to `1.2.0`.

## [1.1.1] — 2026-12-12

### Fixed
- **Antigravity `PreToolUse` bailout & error passthrough (`hooks.py`):** Emit `{"decision": "allow"}` (without `overwrite`) on non-allowlisted, chained, malformed-JSON, or fail-open exception paths for `--format antigravity` so Antigravity delegates cleanly to its normal permission policy instead of rejecting unhandled `run_command` calls (`claude` format continues emitting `{}`).

### Changed
- **`1.1.1` release lockstep:** Bumped all 7 manifests and rebuilt `src/aiorch/mcp/assets/status_app.html` to `1.1.1`.

## [1.1.0] — 2026-12-12

### Added
- **Hotness-ranked `[Lstart-Lend]` repo map (`state/repomap.py`, `state/gitinfo.py`):** Ranked repo map entries by working set, dirty/untracked files, recent 5 commits, clean files, and tests, with Python AST `[Lstart-Lend]` and TS/JS/Go/Rust `[Lline]` coordinates plus `build_hot_symbols_snippet()`.
- **Pre-warmed mid-feature resume & pure-stdlib `SessionStart`/`Stop` (`state/warm_context.py`, `hooks.py`, `state/brief.py`, `state/ide_sync.py`):** Lock-guarded zero-LLM `.ai-context/local/warm_context.json` snapshots refreshed on `save_state()`, `Stop` drift, and `run_check()`, injected under a separate `_WARM_CHAR_CAP = 2800` budget in `SessionStart` (with `os.stat` staleness detection) and `include_warm=True` (`+1200` chars) in `.clinerules/ai-wrap.md` and interactive `resume`.
- **Capture-safe Tier 0 noisy-pass summaries & rich `last_verification` (`state/tier0.py`):** `run_check()` collapses oversized passing runs (`> 60` lines or `> 400` estimated tokens) to a `<= 50`-token summary only when `write_capture()` succeeds (falling back to `truncate_log()` under `AI_WRAP_NO_TELEMETRY=1` or uninitialized repos), preserves short passes (`<= 60` lines and `<= 400` tokens) untouched, and records `capture_path` plus a `240`-char failure `excerpt` in `runtime_state["last_verification"]` for `SessionStart` and resume briefs.
- **Test-run telemetry isolation (`AI_WRAP_NO_TELEMETRY` & `--metrics-only`):** Setting `AI_WRAP_NO_TELEMETRY=1` (or `true`/`yes`/`on`) suppresses metric, capture, and cache-hit counter writes during smoke tests while keeping checks, compression, cache lookups, and handoff state operational. Added `--metrics-only` to `ai-wrap history prune` (and `prune_history(..., metrics_only=True)`) to clear telemetry/savings rows and captures while preserving `handoff_checkpoints`.
- **Pure-stdlib `<50ms` `ai-wrap run` shell offload (`compress/shell_runner.py`, `compress/captures.py`, `entrypoint.py`):** Decoupled `captures.py` to pure stdlib (zero `pydantic`/`typer`/`rich`/`httpx` imports) and added `ai-wrap run -- <cmd>` dispatched directly in `entrypoint.py`. Passes through `<= 60`-line / `<= 400`-token outputs untouched, collapses capture-backed noisy passes (`pytest`, `ruff`, `vitest`, `npm`/`pnpm`/`cargo`/`go`), emits deterministic skeletons for `git diff` and failures, and logs `kind="shell"` savings in SQLite v3 (honoring `AI_WRAP_NO_TELEMETRY=1`).
- **Volatile template failure folding (`compress/skeleton.py`):** `_dedupe()` normalizes only volatile tokens (ISO timestamps, UUIDs, hex pointers, durations) so repeated identical-site failures fold to `repeated N times` with the first exemplar verbatim and up to `10` extra coordinates while keeping distinct `file:line` and exception types separate.
- **Opt-in split-approval `PreToolUse` shell guard (`hooks.py`, `config.py`, `system/ide_wire.py`, `system/wizard.py`, `cli.py`):** Added pure-stdlib `ai-wrap hook-event pre-tool --format auto|antigravity|claude` (`allow` for read-only `git diff|log|status` & `ruff check`/`ruff format --check`, `ask`/rewrite-only for allowlisted test commands, strict `{}` bailout on shell metacharacters, banned flags, `vitest` watch mode, and `AI_WRAP_RAW=1`, with zero `last_hook.json` writes), persisted via `[setup].shell_guard` and `ai-wrap setup --shell-guard / --no-shell-guard`.
- **Offline Cycle 1 + Cycle 2 verification benchmark (`scripts/bench_v1_1.py`):** Self-contained offline benchmark suite (`--strict`, `--json`) validating repomap ranking, cold `SessionStart` warm injection, `.clinerules/ai-wrap.md` cap, Tier 0 & `ai-wrap run` reductions, zero-`pydantic` fast-path overhead, template folding, `git diff` offload, and the `PreToolUse` security matrix in an isolated `TemporaryDirectory`.

### Changed
- **`1.1.0` release lockstep & rules:** Bumped all 7 manifests and rebuilt `src/aiorch/mcp/assets/status_app.html` to `1.1.0`, and updated Antigravity `rules/AGENTS.md` to reference `ai-wrap run -- <cmd>` for ad-hoc shell offload.

## [1.0.1] — 2026-12-11

### Added
- **Deterministic Tier 0 output-reduction credit & repo `[checks]`:** `run_check()` in `state/tier0.py` now credits deterministic skeleton/truncation token savings (`raw_tokens - emitted_tokens`) to `compression_runs` (`kind="tier0"`) and `savings_daily` without double-counting `compress_on_fail=True` runs, raises default timeout from `120s` to `300s`, and configures explicit `[checks]` in `.ai-context/config.toml`.
- **Compound cooldown durations & Switch/Cooldown UX:** `parse_duration_seconds()` and VS Code `parseDurationMinutes()` now accept compound `XhYm` durations (`2h30m`, `1h 15m`, `45m`). Both the MCP App and VS Code webview auto-select the active IDE from `hook_receipt.session_start.format`, add a `codex` subscription chip, add a `Custom` hours/minutes cooldown control, and clarify pre-v0.9 legacy compute rows and empty today-row states in `Daily Savings`.

### Changed
- **Actionable offload rules & shims:** Updated Antigravity `rules/AGENTS.md` (repo + bundled) and `ide_sync.py` shims with concrete `ai-wrap check` / `ai-wrap compress` / `ai-wrap cache` CLI shortcuts alongside MCP tools.
- **`1.0.1` release lockstep:** Bumped all 7 manifests and rebuilt `src/aiorch/mcp/assets/status_app.html` to `1.0.1`.

## [1.0.0] — 2026-12-11

### Added
- **Cursor & Codex CLI lifecycle hooks (`Track 2`):** Extended pure-stdlib `aiorch.hooks` (`--format auto|antigravity|claude|cursor|codex`, Cursor `workspace_roots`/`additional_context`/`loop_count` guard, Codex `hookSpecificOutput.additionalContext`), `probe.py` (`codex` detection respecting `$CODEX_HOME`), `ide_wire.py` (`wire_cursor_hooks`, `wire_codex_hooks`, `supports_mcp_wiring`), and `ai-wrap setup` / `--remove-hooks` across Antigravity, Claude Code, Cursor, and Codex CLI (OpenCode stays on opt-in `AGENTS.md`).
- **OpenAI-compatible loopback & live E2E phases (`Track 2`):** Added Phase 8 to `scripts/e2e_lifecycle.py` (stdlib loopback single-slot `openai_compat` chat SSE + split multi-model embeddings + capability-gated MCP refusals + Cursor/Codex hook checks in `--strict` runs) and optional Phase 9 (`--live-openai-compat <url>` / `--live-embed-url <url>`).
- **Multi-ecosystem compression tuning (`Track 3`):** Expanded `compress/skeleton.py` and `compress/fidelity.py` anchors and error-signature extraction for pytest, Rust/Cargo, JS/TS/pnpm/Vitest, Go, and CI logs while excluding benign zero/version/hash tokens (`SHA256`, `PY312`, `PEP561`, `ES2022`, `test_ValueError`).
- **`1.x` contract freeze (`Track 3`):** Added [`docs/CONTRACTS.md`](docs/CONTRACTS.md) and `tests/test_contracts.py` locking `SESSION_STATE.json` schema `v1`, zero-network `status --json`, the 25-tool / 5-resource / 1-prompt MCP surface, `last_hook.json` `schema_version: 1`, and AST-verified `D5`/pure-stdlib module boundaries.

### Changed
- **Editable MCP App handoff review & chat staging:** Replaced the read-only handoff preview in `ui://ai-wrap/status.html` with an editable draft `<textarea>`, `Attach to Next Chat` (`app.updateModelContext`, staging a chat context pill without auto-sending so you can review or edit before sending), `Clear Attached`, `Copy`, and explicit `Send Now`.
- **`1.0.0` release lockstep:** Bumped all 7 manifests and rebuilt `src/aiorch/mcp/assets/status_app.html` to `1.0.0`.

## [0.9.2] — 2026-12-11

### Fixed
- **Non-repo `ai-wrap setup` workspace guard:** `ai-wrap setup` now defaults `.ai-context/` initialization and VS Code workspace `.vscode/mcp.json` prompts to `[y/N]` (and skips non-interactive workspace writes while preserving global IDE wiring) when run outside a git repository.
- **Instruction-tuned `coder` model filtering:** `recommender.py` now excludes non-instruction-tuned base completion models (`starcoder*`, `santacoder*`, and `-Base` variants) from both `router` and `coder` recommendations so `ai-wrap setup` picks models capable of structured JSON diff/log overlays.

### Changed
- **Idempotent Marketplace & Open VSX publishing:** Added `--skip-duplicate` to `@vscode/vsce@4.1.1` and `ovsx@1.5.0` publish steps in `.github/workflows/release.yml`, and bumped all 7 manifests + rebuilt `src/aiorch/mcp/assets/status_app.html` lockstep to `0.9.2`.

## [0.9.1] — 2026-12-11

### Added
- **Collapsible Handoff details across all 3 UIs:** Extended `_build_handoff()` in `status.py` with `branch`, `head_sha`, `guardrails`, `active_working_set`, and `known_issues`, and rendered them in collapsible `<details>` drawers across the MCP App (`ui://ai-wrap/status.html`), VS Code webview (`dashboard.ts`), and local proxy `/dashboard`.
- **CLI `--version` / `-V` & `handoff update` list flags:** Added eager `--version`/`-V` to `ai-wrap` and `--guardrail`/`-g`, `--working-set`/`-w` (`PATH` or `PATH:PURPOSE`, Windows-drive-safe), `--issue`, and `--clear-*` options to `ai-wrap handoff update`.
- **`doctor` Antigravity plugin sync check:** `ai-wrap doctor` now verifies installed `~/.gemini/config/plugins/ai-wrap/plugin.json` against the CLI version and warns on missing or stale plugin bundles.
- **Project Roadmap (`docs/ROADMAP.md`):** Documented shipped milestones and queued incremental tracks alongside updated [ARCHITECTURE.md](.ai-context/ARCHITECTURE.md) and [README.md](README.md).

### Changed
- **CI Node 24 readiness & Ruff format gate:** Upgraded GitHub Actions in `.github/workflows/ci.yml` and `.github/workflows/release.yml` (`actions/checkout@v7`, `actions/setup-node@v7`, `actions/upload-artifact@v7`, `actions/download-artifact@v8`, `astral-sh/setup-uv@v10.4.2`), formatted `src/` and `tests/` with Ruff, and added `uv run ruff format --check src tests` to `ci.yml`.
- **Lockstep bump to `0.9.1`:** Updated all 7 version manifests and rebuilt `src/aiorch/mcp/assets/status_app.html`.

## [0.9.0] — 2026-12-11

### Added
- **Deterministic-first compression & captures (`Spine A / Phase A1`):** `compress diff`, `compress log`, and Tier 0 checks now produce grounded deterministic skeletons (changed files, hunks, failing tests, error signatures) before optional local LLM overlays, with secret scrubbing, `.ai-context/local/logs/captures/` capture files, fidelity validation with deterministic fallback, SQLite v3 additive schema telemetry, history/capture pruning, and pure-stdlib `last_hook.json` hook receipts.
- **Two-plane telemetry & 3-role model controls (`Spine A / Phase A2`):** Scope-separated `offload.repo` (`This Repo`) vs. `offload.global` (`All Repos`) telemetry, SQLite v2 model-partitioned semantic cache (`semantic_cache.db`), locked global config updates, `ai-wrap models set` + MCP `app_probe_models` / `app_set_models`, and interactive controls across the MCP App (`ui://ai-wrap/status.html`), VS Code extension webview, and nonced proxy `/dashboard`.
- **Optional OpenAI-compatible local runtime & split embeddings (`Spine A / Phase A3`):** `[local_runtime]` (`ollama`, `openai_compat` for `llama-server`/LM Studio/vLLM, or deterministic `none`), split `embed_backend` / `embed_base_url` with exact-only cache fallback when disabled, `ai-wrap models runtime`, capability-gated CLI/MCP/UI model pickers, and `ai-wrap usage` / `ai-wrap context` / `ai-wrap history` coverage across 25 MCP tools (18 model-facing + 7 `app_*`).
- **Opt-in `AGENTS.md` shim (`Spine B`):** `"agents": "AGENTS.md"` in `SHIM_TARGETS` (`ai-wrap sync-ide --target agents` / `--all`, excluded from `DEFAULT_TARGETS`), `.git/info/exclude` registration, `<!-- ai-wrap:managed -->` guard against clobbering unmanaged files, `context_budget` tracking (`ide_shim:agents`), and pure-stdlib stop-hook refresh in `hooks.py`.
- **Automated VS Code `.vsix` packaging & publishing (`Spine B`):** Marketplace assets (`extensions/vscode/LICENSE`, 128×128 RGBA `media/icon.png`, recursive `.vscodeignore`, `package.json` Marketplace metadata), CI `.vsix` build + Python `zipfile` verification in `.github/workflows/ci.yml`, and `vsix-release` in `.github/workflows/release.yml` attaching `ai-wrap-vscode-<version>.vsix` to GitHub Releases and conditionally publishing to VS Code Marketplace (`VSCE_PAT`) and Open VSX (`OVSX_PAT`).

### Changed
- **Documentation & `v0.9.0` lockstep:** Rewrote `README.md`, `extensions/vscode/README.md`, and `plugins/antigravity/README.md` for `v0.9.0`; bumped all 7 manifests lockstep from `0.8.5` to `0.9.0` and rebuilt `src/aiorch/mcp/assets/status_app.html`.

## [0.8.5] — 2026-12-10

### Added
- **Native VS Code dashboard:** **Open Dashboard** now opens an interactive `ai-wrap` panel inside VS Code (preset, handoff, ROI, providers/cooldowns with Clear, Switch & Resume). It works with no proxy running, so the dead `127.0.0.1:8787` Chrome tab is gone; an **Open Proxy URL** button appears only when `ai-wrap serve` is live.
- **`scripts/e2e_lifecycle.py`:** reusable stdlib-only E2E harness that relays a mini project Antigravity -> VS Code/Cline -> Antigravity over the real CLI, MCP stdio server, lifecycle hooks and git (optional `--live-ollama`, `--live-proxy`, `--keep-repo`, `--strict`).

### Changed
- **Compact resume brief:** `build_handoff_prompt()` (resume brief, IDE shims) no longer re-dumps the raw `HANDOFF.md`. It now carries project, branch/HEAD, objective, next action, guardrails, working set, issues, last Tier 0 result, 3 recent commits, live uncommitted files, and the AI diff brief only when one exists.

## [0.8.4] — 2026-12-10

### Changed
- **MCP App:** renamed the Antigravity side-pane tab and resource title from `ai-wrap Status` to `ai-wrap`.

## [0.8.3] — 2026-12-10

### Fixed (found during live Antigravity ↔ VS Code Cline testing)
- **D9 fixed point:** `working_tree_changes` no longer lists the auto-rendered `.ai-context/HANDOFF.md` and `.ai-context/SESSION_STATE.json`, so syncing never self-dirties the handoff.
- **Stale AI Diff Brief:** `refresh_git_facts()` now clears `ai_brief` when new non-`.ai-context/` commits land (a freshly generated brief is no longer wiped by `handoff generate`).
- **Missing Cline shim on resume:** `ai-wrap resume`, MCP `app_prepare_resume`, and **Sync Shims & Copy Resume Brief** now bootstrap missing default shims (`.claude`, `.cursor`, `.clinerules/ai-wrap.md`) via `ensure_default_shims()` (git-excluded; unmanaged files and legacy `.clinerules` files are never overwritten).
- **MCP App:** the resume-brief textarea is deselected after copying.

## [0.8.2] — 2026-12-10

### Added & Fixed
- **VS Code extension cross-IDE parity (`extensions/vscode`):**
  - Added `aiWrap.resume` (**Switch & Resume** — syncs `.clinerules/ai-wrap.md` + active shims, copies brief via VS Code clipboard, and offers 1-click `.ai-context/` + Cline shim init when uninitialized) and `aiWrap.markCooldown` (`1h`/`5h`/`24h` subscription QuickPick).
  - Updated `aiWrap.clearCooldown` to fall back to `ai-wrap resume --clear-cooldown` CLI when `ai-wrap serve` proxy is stopped; added `last_verification` status to the status-bar hover tooltip and `.vscodeignore` for clean `.vsix` packaging.
- **MCP App polish (`ui/mcp-app`, `status_app.html`):** Disabled **Sync Shims & Copy Resume Brief** (with tooltip) when the workspace has no `.ai-context/`, matching **Send handoff to chat** while keeping **Mark Cooldown** active globally.

## [0.8.1] — 2026-12-08

### Fixed
- **MCP App Electron webview UI/UX fixes (`ui/mcp-app`, `status_app.html`):**
  - Replaced native `<datalist>` and `<select>` dropdowns inside the **Switch & Resume** card with in-DOM subscription preset chips (`antigravity`, `cline`, `claude`, `cursor`, `copilot`, `local`) and segmented duration buttons (`1h`, `5h`, `24h`) so popups never render offset on the far side of the IDE iframe.
  - Made the top `#banner` sticky and added an inline status/validation line directly inside **Switch & Resume**.
  - Disabled **Send handoff to chat** (with an explanatory tooltip) when the open workspace has no `.ai-context/`.
  - Split narrow side-pane KPI sub-details (`Cache hits`, `24h usage`, `Context`) onto `.kpi-sub` to prevent awkward multi-line wrapping.
  - Formatted cooldown durations of `>= 60m` cleanly as hours/minutes (`5h`, `4h 59m`, `24h`).

## [0.8.0] — 2026-12-08

### Added
- **Fast deterministic lifecycle hooks & packaged Antigravity plugin (`aiorch.hooks`, `aiorch.entrypoint`, `aiorch.plugins.antigravity`):** Zero-bloat stdlib fast dispatcher (`ai-wrap hook-event session-start` & `stop`, skipping heavy CLI imports outside `.ai-context/` repos and always failing open with exit code `0`). Automatically injects compact `<ai-wrap-handoff>` context at session start for Antigravity IDE and Claude Code (`~/.claude/settings.json`), and refreshes existing gitignored IDE shims deterministically on turn stop when git state drifted. `ai-wrap setup` now wires Antigravity plugin hooks + Claude Code hooks idempotently with `.ai-wrap.bak` backups and `--remove-hooks` uninstall support, and plugin assets are bundled inside the Python package.
- **First-class Cline IDE shim & auto-refresh (`aiorch.state.ide_sync`):** Added `"cline": ".clinerules/ai-wrap.md"` (with legacy single-file `.clinerules` guard and `.git/info/exclude` registration), plus `refresh_existing_shims()` invoked from `save_state()` so active Claude/Cursor/Cline/Copilot shims stay automatically fresh.
- **Cross-IDE `ai-wrap resume` CLI & MCP App Switch/Resume UI (`cli_monitors.py`, `system/clipboard.py`, `status_app.html`):** Added `ai-wrap resume [--distill] [--cooldown <name> --for 5h] [--clear-cooldown <name>] [--copy] [--json]` with Unicode-safe Win32/macOS/WSL/Wayland/X11/headless-file clipboard support; added app-only MCP tools `app_set_cooldown` and `app_prepare_resume` powering the new **Switch & Resume** card in `ui://ai-wrap/status.html` (with selectable brief fallback); surfaced all active subscription cooldowns via `list_active_cooldowns()` in `status_report()`.
- **Machine-local Tier 0 `last_verification` tracking (`tier0.py`, `brief.py`, `status.py`):** Records latest Tier 0 check outcome/duration/timestamp in machine-local `runtime_state` (zero git dirt, D-0002 compliant) and surfaces it in `<ai-wrap-handoff>` briefs, `status_report()`, and the MCP App `Handoff` card.

### Fixed & Hardened
- **Security & prompt-injection boundaries (`filtering.py`, `brief.py`, `hooks.py`):** Excluded `.env*`, `*.pem`, `*.key`, `*.p12`, `*secret*`, and `credentials.json` from diff compression; added `scrub_secrets()` to redact common tokens/keys/auth headers/URIs; escaped closing `</ai-wrap-handoff>` and `<!-- ai-wrap:managed -->` markers in rendered handoff briefs.
- **Concurrency, Windows safety & SQLite fast-path (`config.py`, `store.py`, `gitinfo.py`, `db.py`):** Added cross-process `file_lock` around `save_state()`, Windows `PermissionError` retry + byte-identical no-op skip in `atomic_write_text()`, `GIT_OPTIONAL_LOCKS=0` in `gitinfo`, SHA-deduplicated `completed_steps`, non-git guard in `install_post_commit_hook()`, and `PRAGMA user_version` schema fast-path in SQLite.
- **Ollama thinking-model & compatibility hardening (`compress/ollama_client.py`):** Disabled verbose thinking (`think: false` with HTTP 400 fallback for older Ollama servers), added `num_predict` cap (`1024`), and stripped `<think>...</think>` blocks and markdown code fences before structured validation.

## [0.7.0] — 2026-12-08

### Added
- **Multi-window usage & quota monitor (`aiorch.telemetry.usage`, `ai-wrap usage`):** Tracks `1h`, `5h`, `24h`, `7d`, and `monthly` token and estimated-USD budgets per subscription (`[subscriptions.*]`), model, project, and client; includes built-in model pricing table, runaway-loop detector, passive upstream rate-limit header capture (`x-ratelimit-*`, `anthropic-ratelimit-*`, `retry-after`), `X-AI-Wrap-Agent`/`User-Agent` client tagging, deduplicated local-only Claude Code JSONL metadata sync (`ai-wrap usage sync`), and manual usage logging (`ai-wrap usage log`).
- **Context budget monitor (`aiorch.state.context_budget`, `ai-wrap context`):** Estimates current repo-map, handoff, and session context footprint against configurable window limits with actionable trim suggestions.
- **Lean history & handoff checkpoints (`aiorch.telemetry.history`, `ai-wrap history`):** Automatically saves capped `handoff_checkpoints` on state updates; supports `history`, `history show`, `history diff`, `history restore`, `history prune`, and `--csv` export while keeping SQLite strictly metadata-only.
- **Expanded MCP server (`21` tools) & UI surfacing:** Added read-only `get_usage`, `get_context_budget`, and `get_history` MCP tools, optional per-call `path` overrides across all repo-scoped MCP tools for global multi-workspace use, and surfaced `usage_summary` and `context_budget` in `ai-wrap status`, `/dashboard`, and the interactive MCP App (`ui://ai-wrap/status.html`).
- **Architecture guardrails (`D-0007`, `D-0008`):** Recorded the practical real-world viability / anti-over-engineering guardrail in `.ai-context/DECISIONS.md` and `.ai-context/ARCHITECTURE.md`.

### Fixed
- **Antigravity MCP config path & global multi-workspace `--path` scoping (`probe.py`, `ide_wire.py`, `cli.py`, `mcp/tools.py`):** Corrected Antigravity's global MCP path to `~/.gemini/config/mcp_config.json` (omitting redundant `"type": "stdio"`), omitted hardcoded `--path` from global IDE MCP configs (`antigravity`, `cursor`, `claude_code`, `cline`) while preserving workspace `.vscode/mcp.json` scoping, and enabled per-call `path` override in MCP tools.
- **Proxy Ollama passthrough filtering (`proxy/adapters/openai_compat.py`):** Prevented 404s when clients pass cloud or placeholder model names (`auto`, `claude-*`, `gemini-*`, `gpt-*`) to local Ollama routes.
- **`llmfit 0.4.8` schema & router filtering (`system/recommender.py`):** Adapted to `memory_required_gb`/`params_b` output, filtered unpullable non-Ollama tags and non-router models (`starcoder2`), added `--use-llmfit/--no-use-llmfit` CLI toggle, and surfaced live `%` pull progress during Ollama `/api/pull`.
- **Semantic cache calibration & CLI markup (`cache/semantic.py`, `cli.py`, `mcp/tools.py`):** Added an exact-match fast path (`score=1.0`, zero embedding calls), calibrated `DEFAULT_CACHE_THRESHOLD` to `0.78` for `nomic-embed-text` asymmetric embeddings, and fixed literal `[green]HIT[/green]` markup in `ai-wrap cache lookup`.
- **Windows & non-TTY hardening (`ide_wire.py`, `wizard.py`, `probe.py`):** Switched IDE JSON merges to `utf-8-sig` (handling Windows UTF-8 BOM files), guarded interactive prompts against non-TTY and `--dry-run` hangs, and fixed `_cline_settings_path` to respect `home_dir` when `%APPDATA%` is set.

## [0.6.0] — 2026-12-08

### Added
- **Cross-platform machine probe (`aiorch.system.probe`) & `ai-wrap doctor`:** Zero-dep stdlib detection of OS, RAM, NVIDIA/AMD/Apple Silicon VRAM, developer tools (`git`, `uv`, `ollama`, `llmfit`), installed IDEs (`Antigravity`, `VS Code`, `Cursor`, `Claude Code`, `Cline`), and cloud key presence (boolean only), exposed via CLI `ai-wrap doctor [--json]` and MCP tool `doctor` (`18` tools total).
- **Model recommender (`aiorch.system.recommender`) & expanded hardware profiles:** Added `cpu`, `6gb`, `12gb`, and `24gb` profiles; integrates `llmfit` (`AlexsJones/llmfit`) when installed with a curated zero-dep hardware scorer fallback, numbered interactive choices, and Ollama `/api/pull` streaming.
- **Guided onboarding (`ai-wrap setup`) & per-IDE MCP wiring (`aiorch.system.ide_wire`):** Interactive and `--yes` / `--dry-run` setup flows with ask-per-IDE confirmation, safe JSON merging, `.ai-wrap.bak` backups, and zero-prereq OS bootstrap scripts ([scripts/install.sh](scripts/install.sh), [scripts/install.ps1](scripts/install.ps1)).
- **Toolchain-aware Tier 0 detection (`aiorch.state.tier0`):** Auto-detects `uv`, `poetry`, `.venv`, direct binaries, `pnpm`/`yarn`/`bun`/`npm` scripts, `go.mod`, and `Cargo.toml`.

## [0.5.0] — 2026-12-07

### Added
- **Zero-dep structural repo map (`aiorch.state.repomap`):** Added Python AST + lightweight JS/TS/Go/Rust symbol/signature extractor prioritized by `active_working_set` and bounded by token budget, exposed via `ai-wrap map` CLI and `get_repo_map` MCP tool.
- **Gitignored IDE rule shims (`aiorch.state.ide_sync`):** Added opt-in projection of `.ai-context/` handoffs into `.claude/CLAUDE.local.md`, `.cursor/rules/ai-wrap.mdc`, and optional `.github/copilot-instructions.md` (with `<!-- ai-wrap:managed -->` overwrite protection and automatic `.git/info/exclude` registration), exposed via `ai-wrap sync-ide [--clean]` CLI and `sync_ide` MCP tool.
- **Anthropic `/v1/messages` proxy ingress (`aiorch.proxy.anthropic_ingress`):** Added `POST /v1/messages` (non-streaming, SSE streaming, `tool_use`/`tool_result`, `@tag` routing, failover, and handoff injection) and `POST /v1/messages/count_tokens` in `ai-wrap serve` so Claude Code CLI (`ANTHROPIC_BASE_URL=http://127.0.0.1:8787`) can route through `ai-wrap`.

## [0.4.0] — 2026-12-07

### Added
- **Interactive MCP App (`ui://ai-wrap/status.html`):** Extended `aiorch.mcp.server` with `_meta` and `structuredContent` support (`ToolResult`), pre-bundled `@modelcontextprotocol/ext-apps` UI from `ui/mcp-app/` into `src/aiorch/mcp/assets/status_app.html` (zero Node.js required at runtime, `AI_WRAP_APP_HTML` dev override), and exposed `open_dashboard` (with Antigravity `aux_pane` + `global` entrypoints) plus app-only tools `app_refresh_status`, `app_set_preset`, and `app_clear_cooldown`.
- **CLI `ai-wrap preset` command:** View or persist the active routing preset (`max_quality`, `balanced`, `quota_saver`) directly from the CLI.
- **VS Code status-bar extension (`extensions/vscode/`):** Displays live preset, handoff staleness, local offload %, and cooldown count; polls `/api/status` when `ai-wrap serve` is running and falls back seamlessly to `ai-wrap status --json` via CLI, with quick actions to switch presets, update handoffs, clear cooldowns, and open the local dashboard.

## [0.3.0] — 2026-12-07

### Added
- **`savings_daily` rollup & `ai-wrap status --json`:** Added daily SQLite aggregation (`local_tokens`, `cloud_tokens`, `compression_tokens`, `cache_hits`, `cache_tokens_saved`, `tier0_runs`) and machine-readable JSON output for `ai-wrap status --json` (plus `rich.markup.escape` in panel rendering).
- **Allowlisted Tier 0 runner (`aiorch.state.tier0`):** Added `ai-wrap check` CLI command and `run_tier0` MCP tool executing allowlisted stack or `.ai-context/config.toml` `[checks]` commands without shell interpolation, with optional Ollama failure-log compression.
- **Local semantic Q&A cache (`aiorch.cache.semantic`):** Added `OllamaClient.embed()` (`/api/embed`) and a zero-dependency SQLite cosine cache (`nomic-embed-text`, asymmetric `search_document:`/`search_query:` prefixes, `embed_num_gpu=0` on `6gb` to protect VRAM, auto-scoped by `head_sha`), exposed via `ai-wrap cache` CLI and `cache_lookup`/`cache_store` MCP tools.
- **Antigravity Plugin bundle (`plugins/antigravity/`):** Added publishable `plugin.json`, `mcp_config.json`, `rules/AGENTS.md`, and `skills/ai-wrap-workflow/SKILL.md`.

## [0.2.0] — 2026-12-07

### Added
- **Optional `[proxy]` extra:** Moved `fastapi` and `uvicorn` out of core dependencies into `ai-wrap[proxy]` so core `.ai-context/` + Ollama compression + MCP installs require only 4 dependencies (`typer`, `httpx`, `pydantic`, `rich`).
- **MCP Pull-Forward & Hardening:** Added `compress_log` tool, `prompts/list` + `prompts/get` (`handoff_brief`), `ToolAnnotations` (`readOnlyHint`/`destructiveHint`/`idempotentHint`/`openWorldHint`), extended `update_handoff` (`append_known_issues`, `guardrails`, `active_working_set`, `no_commits`), strict `-32602`/`-32002`/`-32603` JSON-RPC handling, and forced UTF-8/`\n` stdio streams on Windows.
- **6 GB VRAM Resident-Aware Triage:** Added Ollama `/api/ps` `loaded_models()` check and `num_gpu` option so `max_loaded_models <= 1` profiles skip cold swaps or reuse already-loaded coder models.
- **CLI & Stack Improvements:** Added `--profile` flag across `compress`, `handoff generate`, and `serve`; added `Stack.GENERIC` auto-detection fallback; added VS Code `.vscode/mcp.json` (`"servers"`), Cline, and Antigravity snippets in `ai-wrap mcp config`; added `py.typed`, `LICENSE`, `CONTRIBUTING.md`, `SECURITY.md`, and GitHub Actions CI + PyPI Trusted Publishing workflows.

### Fixed
- **Rolling 60-minute quota & streaming metering:** Replaced top-of-hour `provider_windows` buckets with true trailing 60-minute `quota_events` in `~/.ai-wrap/telemetry.db` (charging HTTP 200 only); injected `stream_options={"include_usage": True}` on OpenAI-compatible streams; logged aborted streams as `502` instead of `200`.
- **Proxy security & concurrency:** Added loopback `Host` header allowlist, `Origin`/`Sec-Fetch-Site` CSRF checks on `/api/*` mutations, `anyio.to_thread.run_sync` off-loop execution, adapter `lifespan` cleanup, and XSS/a11y hardening on `/dashboard`.
- **Anthropic & failover correctness:** Coalesced consecutive `role="tool"` turns, mapped `developer` and `stop_sequences`, counted `cache_*` input tokens, handled SSE `error` events and invalid HTTP 200 JSON (`502`), skipped missing-key cloud adapters instead of 401 aborts, pinned `/v1/models` model IDs, and kept `active_provider` out of git-tracked `SESSION_STATE.json`.
- **Storage, Windows & compression safety:** Section-scoped TOML patching with `tomllib` verification in `set_global_preset`, Windows-safe closed-file `atomic_write_text`, thread-safe SQLite WAL init + `busy_timeout=10000`, `status.py` connection-leak & Phase-2 DB fixes, LF-only worktree-aware git hooks, `--ref` flag-injection guard, 0-commit repo diff support, nested monorepo lockfile filtering, and risk-ranked diff truncation.

## [0.1.0] — 2026-12-05

### Added
- Initial MVP across Phases 0–4: `.ai-context/` state & handoff protocol (`init`, `status`, `handoff update`, `validate`), local Ollama diff/log compression CLI (`compress diff`, `compress log`, `handoff generate`, `hook install`), OpenAI-compatible localhost proxy (`serve`), and JSON-RPC 2.0 stdio MCP server + `/dashboard`.
