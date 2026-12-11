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

---

## Queued Incremental Tracks

Picked up incrementally based on real daily-driver usage:

### Next Patch (v0.9.2 Queue — Implemented on `main`, Pending Release)
- **Non-repo `ai-wrap setup` workspace guard *(implemented)*:** Default workspace prompts (`Initialize .ai-context/` and workspace `.vscode/mcp.json`) to `[y/N]` (and skip non-interactive workspace writes) when `cwd` is not a git repository (e.g., `C:\Windows\System32` or `$HOME`), preventing stray workspace files in system or home directories.
- **Instruction-tuned `coder` model filtering *(implemented)*:** Exclude base code-completion models (such as `starcoder2`, `santacoder`, and `-Base` variants) from both `router` and `coder` recommendations in `src/aiorch/system/recommender.py` so `ai-wrap setup` recommends models capable of structured JSON diff/log overlays.

### Track 1 — Distribution & Package Managers
- **VS Code Marketplace & Open VSX auto-publishing:** Configure `VSCE_PAT` and `OVSX_PAT` repository secrets (plus one-time `ovsx create-namespace ai-wrap`) so tagged releases automatically publish `.vsix` to both registries alongside GitHub Releases.
- **Homebrew & Winget manifests:** Publish `Formula/ai-wrap.rb` and Winget manifests pointing at GitHub Release / PyPI artifacts once `0.9.x` stabilizes.

### Track 2 — Live Runtime & Multi-IDE Verification
- **Live `llama-server` / `openai_compat` E2E run:** Smoke-test Phase A3 end-to-end against a running `llama.cpp` `llama-server` instance (chat completion + split Ollama/HTTP embeddings + single-slot capability UI).
- **Additional IDE lifecycle hook targets:** Extend `ai-wrap setup` hook wiring beyond Antigravity + Claude Code (e.g., Cursor, Codex CLI, OpenCode) as their hook schemas stabilize.

### Track 3 — `v1.0.0` Stability & Contract Freeze
- **Real-world compression tuning:** Refine deterministic diff/log skeletons and fidelity-gate thresholds based on daily repository and CI failure logs.
- **Contract freeze:** Lock `.ai-context/SESSION_STATE.json` schema v1, `status --json` payload contracts (`offload`, `roi`, `models`, `handoff`), and the 25-tool MCP surface for `1.0.0`.
