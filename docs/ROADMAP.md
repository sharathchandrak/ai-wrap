# ai-wrap Roadmap

Living status and upcoming tracks for `ai-wrap` (governed by [D-0007](../.ai-context/DECISIONS.md#d-0007--practical-real-world-viability-and-anti-over-engineering-guardrail): lean 4-dependency core, passive/zero-token observability, no fragile IDE scraping).

---

## Shipped

| Milestone | Version | Summary | Design / Notes |
| :--- | :--- | :--- | :--- |
| **Core, MCP App, Repo Map & Hooks** | `v0.2.0` – `v0.8.5` | `.ai-context/` handoff protocol, optional `[proxy]` failover gateway, zero-dep semantic Q&A cache, Tier 0 runner, bundled MCP App (`ui://ai-wrap/status.html`), VS Code webview dashboard, pure-stdlib lifecycle hooks, and E2E harness (`scripts/e2e_lifecycle.py`). | [adr-001-unified-architecture.md](adr-001-unified-architecture.md) |
| **Spine A (Phases A1–A3)** | `v0.9.0` | Deterministic-first diff/log/Tier 0 skeletons, secret scrubbing & bounded captures, fidelity gate, SQLite v3 telemetry, two-plane `offload.repo` / `offload.global` accounting, model-partitioned cache v2, `[local_runtime]` (`ollama`, `openai_compat` / `llama-server`, `none`), split embeddings, capability-gated 3-surface UIs, and `last_hook.json` receipts. | [verifiable-local-offload.md](designs/verifiable-local-offload.md) |
| **Spine B (Interop & Distribution)** | `v0.9.0` | Opt-in `AGENTS.md` shim (`--target agents`), automated VS Code `.vsix` CI verification & GitHub Release attachment, PyPI Trusted Publishing, and `v0.9.0` documentation overhaul. | [spine-b-distribution-and-docs.md](designs/spine-b-distribution-and-docs.md) |
| **Daily-Driver Polish & CI Hygiene** | `v0.9.1` | Collapsible Handoff card sub-sections (`branch`, `head_sha`, `guardrails`, `active_working_set`, `known_issues`) across MCP App, VS Code webview, and `/dashboard`; `ai-wrap --version`/`-V`; `handoff update` list flags (`--guardrail`, `--working-set`, `--issue`); `doctor` Antigravity plugin version drift check; Node 24 GitHub Actions upgrade; and Ruff `format --check` CI enforcement. | [CHANGELOG.md](../CHANGELOG.md) |
| **Setup & Registry Release Polish** | `v0.9.2` | Non-repo `ai-wrap setup` workspace prompt/write guard (`[y/N]` outside git repos), base completion model filtering (`starcoder*`, `santacoder*`, `-Base`) in `recommender.py`, idempotent `--skip-duplicate` VS Code Marketplace & Open VSX auto-publishing (`VSCE_PAT` / `OVSX_PAT`), and `0.9.2` lockstep. | [CHANGELOG.md](../CHANGELOG.md) |
| **Live Runtime & Multi-IDE Verification (Track 2)** | `v1.0.0` | Cursor (`~/.cursor/hooks.json`, `additional_context`, `loop_count` guard) & Codex CLI (`~/.codex/hooks.json`, `$CODEX_HOME`, hooks-only) lifecycle hooks in `hooks.py` / `setup` / `--remove-hooks` (OpenCode stays on opt-in `AGENTS.md` shim per `D-0007`), plus Phase 8 stdlib loopback `openai_compat` + split-embedding E2E and optional `--live-openai-compat` in `scripts/e2e_lifecycle.py`. | [DECISIONS.md](../.ai-context/DECISIONS.md#d-0014--track-2-multi-ide-lifecycle-hooks-cursor-codex-cli-and-openai-compatible-e2e-verification) |
| **`v1.0.0` Stability, Contract Freeze & Handoff UX (Track 3)** | `v1.0.0` | Multi-ecosystem skeleton/fidelity tuning (pytest, Rust/Cargo, JS/TS/pnpm/Vitest, Go, CI runner anchors; false-positive code filtering), frozen `1.x` contracts in [`CONTRACTS.md`](CONTRACTS.md) + `tests/test_contracts.py`, editable MCP App handoff draft & `updateModelContext` chat staging, and `1.0.0` lockstep. | [CONTRACTS.md](CONTRACTS.md) |
| **`v1.1` Zero-Click Context & Resume Engine (Cycle 1 & Cycle 2)** | `v1.1.0` – `v1.1.1` | **Cycle 1:** hotness-ranked `[Lstart-Lend]` `repomap.py`, lock-guarded `.ai-context/local/warm_context.json`, pure-stdlib `SessionStart`/`Stop` warm injection + `.clinerules/ai-wrap.md` `include_warm`, capture-safe Tier 0 noisy-pass summaries, and `AI_WRAP_NO_TELEMETRY=1` / `--metrics-only`. **Cycle 2:** pure-stdlib `<50ms` `ai-wrap run -- <cmd>` (`shell_runner.py` + decoupled `captures.py`), volatile template failure folding (`skeleton.py`), opt-in split `allow`/`ask` `PreToolUse` shell guard (`[setup].shell_guard`), and offline `scripts/bench_v1_1.py`. | [v1.1-zero-click-context-engine.md](designs/v1.1-zero-click-context-engine.md) |
| **`v1.2` Worktree Sharing & Durable File-Scoped Context (Cycle 3 & Cycle 4)** | `v1.2.0` | **Cycle 3:** pure-stdlib `shared_context_root()` sharing `telemetry.db` and `semantic_cache.db` across linked git worktrees while keeping `warm_context.json`, `captures/`, and `last_hook.json` per worktree. **Cycle 4:** schema v3 `semantic_cache.db` with `related_files` SHA-256 scoping (`--file` / MCP `related_files`) and soft-stale hints (`--fresh-only` / `include_stale=False`), public-first per-file capped `get_repo_map` (`2/92` → `34/92` files), clean-HEAD recent-5-commits `warm_context.json` fallback, and pure-stdlib `read_git_head_sha()` fixing D9 false-stale banners. | [CHANGELOG.md](../CHANGELOG.md) |

---

## Queued Incremental Tracks

Picked up incrementally based on real daily-driver usage (`v1.1.x` / `v1.2` enhancement cycles + Track 1):

### Active Dogfooding Enhancement Cycles
- **Cycle 3 — Worktree-Shared Telemetry & Q&A Cache *(implemented)*:** Pure-stdlib `shared_context_root()` shares `telemetry.db` and `semantic_cache.db` across linked git worktrees while keeping `warm_context.json`, `captures/`, and `last_hook.json` per worktree.
- **Cycle 4 — Durable File-Scoped Q&A Cache, Repomap & Clean-HEAD Warm Context *(implemented)*:** Schema v3 `semantic_cache.db` with `related_files` SHA-256 scoping (`--file` / MCP `related_files`) and soft-stale hints (`include_stale=False` / `--fresh-only`), public-first per-file capped `get_repo_map` (`2/92` -> `25+/92` files), clean-HEAD recent-5-commits `warm_context.json` fallback, and pure-stdlib `read_git_head_sha()` eliminating D9 false-stale banners.
- **Cycle 5 — `v1.1` Observability & Context-Budget UI Polish:** Surface `warm_context` freshness, `shell_guard` status, per-kind savings breakdown (`shell` / `tier0` / `diff` / `log`), and explicit `context_budget` warning details across `status`, MCP App, VS Code webview, and `/dashboard`.
- **Cycle 6 — Live Dogfood Tuning:** Tune PowerShell/`PreToolUse` patterns, noisy-pass parser coverage, and live Antigravity ↔ VS Code/Cline resume behavior from Cycles 3–5 observations.

### Track 1 — Distribution & Package Managers
- **VS Code Marketplace & Open VSX auto-publishing *(shipped in `v0.9.2`)*:** `VSCE_PAT` and `OVSX_PAT` secrets configured (`ai-wrap` publisher/namespace); tagged releases attach `.vsix` to GitHub Releases and auto-publish to both registries with `--skip-duplicate`.
- **Homebrew & Winget manifests:** Publish `Formula/ai-wrap.rb` and Winget manifests pointing at GitHub Release / PyPI artifacts once `0.9.x` stabilizes.

### Track 2 — Live Runtime & Multi-IDE Verification *(shipped in `v1.0.0`)*
- **Loopback + live `llama-server` / `openai_compat` E2E harness *(shipped)*:** `scripts/e2e_lifecycle.py` Phase 8 runs a stdlib loopback single-slot `openai_compat` + split multi-model embedding check on every `--strict` run, and `--live-openai-compat <url>` (optional `--live-embed-url <url>`) smoke-tests a running `llama.cpp` `llama-server` / LM Studio instance end-to-end.
- **Additional IDE lifecycle hook targets *(shipped for Cursor & Codex CLI)*:** `ai-wrap setup` and `hooks.py` now wire Cursor (`~/.cursor/hooks.json`) and Codex CLI (`~/.codex/hooks.json` / `$CODEX_HOME`) alongside Antigravity and Claude Code (`--remove-hooks` cleans all four). OpenCode remains on the opt-in `AGENTS.md` shim (`ai-wrap sync-ide --target agents`) per `D-0007` since it uses TypeScript plugins rather than declarative JSON hooks.

### Track 3 — `v1.0.0` Stability & Contract Freeze *(shipped in `v1.0.0`)*
- **Real-world compression tuning *(shipped)*:** Expanded `compress/skeleton.py` and `compress/fidelity.py` across pytest, Rust/Cargo, JS/TS/pnpm/Vitest, Go, and CI logs while excluding benign zero/version/hash tokens (`SHA256`, `PY312`, `PEP561`, `ES2022`, `test_ValueError`).
- **Contract freeze *(shipped)*:** Documented `1.x` compatibility policy and contracts in [docs/CONTRACTS.md](CONTRACTS.md) and locked `.ai-context/SESSION_STATE.json` schema `v1`, `status --json` (14 keys + `offload`/`roi`/`models`/`handoff`), the 25-tool / 5-resource / 1-prompt MCP surface, `last_hook.json` `schema_version: 1`, and AST-checked `D5`/pure-stdlib boundaries in `tests/test_contracts.py`.
