# Decisions — ai-wrap

ADR-lite log. Purpose: prevent a newly switched-in model or IDE from reverting prior
work because it cannot see *why* a choice was made. Add one entry per significant
decision (MCP `record_decision` or by hand); supersede an entry with a new one rather
than editing it. `ai-wrap context archive` moves old entries to
`.ai-context/archive/DECISIONS-archive.md`.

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

## Archived Decisions

<!-- ai-wrap:archived-decisions -->
Full history: `.ai-context/archive/DECISIONS-archive.md`.

- **D-0001** — Adopt the ai-wrap state & handoff protocol
- **D-0002** — Split optional [proxy] extra, move quotas global, and harden MCP stdio
- **D-0003** — Zero-dep SQLite semantic cache, allowlisted Tier 0 runner, and Antigravity plugin
- **D-0004** — Pre-bundled single-file MCP App (ui://) and dual-mode VS Code extension
- **D-0005** — Zero-dep AST/regex repo map, .git/info/exclude IDE shims, and Anthropic /v1/messages ingress
- **D-0006** — Zero-dep machine probe, llmfit-backed recommender, and ask-per-IDE setup wizard
- **D-0007** — Practical real-world viability and anti-over-engineering guardrail
- **D-0008** — Multi-window usage monitor, context budget monitor, and lean history manager
- **D-0009** — Deterministic cross-IDE lifecycle hooks, Cline shim, and resume workflow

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

## D-0018 — Deterministic context archival (Cycle 7) and all-OS Homebrew / Winget standalone bundles (Track 1)

- Date: 2026-12-12
- Status: accepted
- Decision: Archive older `DECISIONS.md` entries and `completed_steps` via `ai-wrap context archive` (`state/archive.py`) into `.ai-context/archive/` while scanning both active and archived decisions in `next_decision_id()`. Package Homebrew (`Formula/ai-wrap.rb`) and WinGet `1.10.0` (`sharathchandrak.ai-wrap`) from PyInstaller `--onedir` standalone core bundles (`windows-x64`, `macos-arm64`, `linux-x64`) built in `release.yml` via `scripts/build_binary.py` and `scripts/gen_manifests.py`, with frozen-binary guards in `ide_wire.py`/`hooks.py` and optional `HOMEBREW_TAP_TOKEN` tap sync.
- Rationale: Keeps long-lived `.ai-context/` green without losing history and lets Homebrew/WinGet users install zero-dependency standalone binaries without bundling FastAPI/uvicorn into core.
- Consequences: Every PR must update relevant docs, architecture/design diagrams, and `.ai-context/` handoff state alongside code changes; standalone bundles carry core (`state`, `compress`, `mcp`) while `[proxy]` stays on `uv tool install "ai-wrap[proxy]"`.

## D-0020 — `update_state` write path and lock scope

- Date: 2026-12-18
- Status: accepted
- Decision: Every change to `SESSION_STATE.json` goes through `store.update_state(root, mutate, …)`: take `.ai-context/local/state.lock`, reload, refresh git facts, apply `mutate`, write `SESSION_STATE.json` and `HANDOFF.md`, release. Warm-context, shim refresh and checkpoints run after the release; prompts and LLM calls run before the lock. Nested use in one thread raises `StateError` at once. `state_fingerprint()` (SHA-256 of `SESSION_STATE.json`) tells a caller whether another session wrote in between. `handoff generate` records new commits like `handoff update`; `--no-commits` / `no_commits` is the explicit skip. `save_state` remains for whole-state writes (init, history restore). The state lock is an OS lock, and Windows and WSL processes on one checkout do not see each other's. So just before writing, `update_state` takes a short exclusive marker file (`.ai-context/local/state.write`, created with `O_EXCL`, which both OSes honour), checks that `SESSION_STATE.json` is still the content it read, and writes; if the file changed it starts over from the new content (at most five attempts, then a `StateError` and nothing is written). `mutate` may therefore run more than once and changes only the state it is given; side effects go in `before_write`, which runs once, after the check. A marker older than 30 seconds is treated as left by a stopped process and removed.
- Rationale: Saving a whole snapshot loaded before a prompt or an LLM call reverted other sessions' edits; `handoff generate` moved the recorded head without recording commits.
- Consequences: A later state-repository refactor can move the lock, `update_state` and the fingerprint check into one class without changing callers.

## D-0022 — Decision log integrity: same-ID entries, one lock, UTF-8

- Date: 2026-12-18
- Status: accepted
- Decision: `context archive` merges identical copies of an entry and stops, changing nothing, when different entries share an ID; `--renumber` gives later copies the next free ID and notes the old one. `record_decision` and `context archive` read and write `DECISIONS.md` under `.ai-context/local/state.lock`. Multi-line fields are indented under their list item, so `## ` lines and code fences stay inside the entry. Context files that are not valid UTF-8 are left unchanged with a message.
- Rationale: Entries from different branches can share an ID; merging by ID alone dropped text; separate MCP processes lost entries; replacement characters corrupted non-UTF-8 files.
- Consequences: `DECISIONS.md` is no longer described as append-only: entries are appended, and `context archive` moves old ones to `.ai-context/archive/`.
