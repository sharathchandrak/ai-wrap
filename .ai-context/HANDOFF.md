# Handoff — ai-wrap

> Updated 2026-12-10 17:21 UTC · Branch `main` · HEAD `7da674c` · Provider: local
> Maintained by ai-wrap. `(auto)` sections refresh via `ai-wrap handoff update`; other sections are human-owned.

## Project Identity & Stack
- **Project:** ai-wrap
- **Stack:** python
- **Machine mirror:** `.ai-context/SESSION_STATE.json` (schema v1)

## Architectural Guardrails
_None recorded._

Full records: `.ai-context/ARCHITECTURE.md`, `.ai-context/DECISIONS.md`.

## Current Objective
Completed and verified Spine A Phase A2 (Stages 1-3: scope-separated telemetry, partitioned semantic cache v2, locked config, on-demand model registry/CLI/MCP controls, and 3-surface UI clarity/CSP updates).

## Completed Steps
- [x] feat: phase 3 — OpenAI-compatible proxy, tiered routing, failover (`e9b07a9`)
- [x] feat: clean 400 on malformed JSON + phase 3 docs/closeout (`d1794fb`)
- [x] feat: phase 4 — MCP stdio server + zero-build status dashboard (MVP complete) (`5ea7e79`)
- [x] feat: phase 5a — harden storage, proxy security, Windows stdio/hooks, 6GB VRAM routing, and MCP pull-forward (`de1ab99`)
- [x] feat: phase 5b — OSS v0.2 packaging, optional [proxy] extra, docs, CI, and dogfooded .ai-context (`ee96a47`)
- [x] feat: phase 5c — savings_daily, status --json, run_tier0, local semantic cache, and Antigravity plugin (`587a22b`)
- [x] feat: phase 5c.4 — interactive MCP App (ui://) and VS Code status-bar extension (`cb74d5b`)
- [x] feat: phase 5d — repo map, gitignored IDE shims, and Anthropic /v1/messages ingress (`0327b2c`)
- [x] chore: release readiness — wheel verification, CI Node/package checks, and version lockstep (`2a1c895`)
- [x] chore: add GitHub repository metadata URLs (`04fe6ac`)
- [x] ci: exclude macos-latest Python 3.13 to avoid runner queue timeouts (`4c3b877`)
- [x] feat: v0.6.0 — universal machine probe, llmfit model recommender, doctor/setup wizard, and 1-line installers (`bc87d14`)
- [x] feat: v0.7.0 — live bugfixes, D-0007 guardrail, and usage/context/history monitors (`6b40798`)
- [x] fix: target ~/.gemini/config/mcp_config.json and scope global IDE MCP configs without hardcoded --path (`74e563b`)
- [x] docs: add v0.7.0 changelog and refresh release handoff (`e148732`)
- [x] feat: v0.8.0 — deterministic lifecycle hooks, Cline shim, resume CLI, and hardening (`d3177b5`)
- [x] fix: v0.8.1 — replace native MCP App dropdowns with in-DOM controls and polish side-pane UX (`bc603da`)
- [x] feat: v0.8.2 — VS Code extension cross-IDE Switch & Resume parity and MCP App polish (`c7d7a00`)
- [x] fix: use dynamic UTC timestamp in Claude Code usage sync test (`d638699`)
- [x] fix: v0.8.3 — exclude auto-state from working tree, expire stale ai_brief, and ensure default shims on resume (`89453fa`)
- [x] chore: rename MCP App aux pane title to ai-wrap (`9fea123`)
- [x] chore: release v0.8.4 — rename MCP App aux pane title to ai-wrap (`cc02e51`)
- [x] feat: v0.8.5 — compact cross-IDE resume brief, native VS Code webview dashboard, and E2E lifecycle harness (`372fac7`)
- [x] feat: implement Phase A1 deterministic-first verifiable offload (`87540cd`)

## Active Working Set
- `docs/designs/phase-a2-telemetry-ui-controls.md` — Phase A2 technical design doc — Stages 1-2 Complete, moving to Stage 3
- `src/aiorch/system/models.py` — Stage 2 Complete (100% branch coverage): fast 2s fail-open probe_local_models & switch_profile_models
- `src/aiorch/cli_monitors.py` — Stage 2 Complete: ai-wrap models & models set CLI with JSON error envelopes
- `src/aiorch/mcp/tools.py` — Stage 2 Complete: app_probe_models & allowlisted app_set_models + offload text summary
- `ui/mcp-app/src/app.ts` — Stage 3 target: in-DOM 3-role chip pickers, #handoff-drawer, scope taxonomy & poll isolation

### Working tree changes (auto)
- `M` `.ai-context/ARCHITECTURE.md`
- `M` `.ai-context/DECISIONS.md`
- `M` `docs/designs/verifiable-local-offload.md`
- `M` `extensions/vscode/src/dashboard.ts`
- `M` `extensions/vscode/src/extension.ts`
- `M` `scripts/e2e_lifecycle.py`
- `M` `src/aiorch/cache/semantic.py`
- `M` `src/aiorch/cli.py`
- `M` `src/aiorch/cli_monitors.py`
- `M` `src/aiorch/compress/ollama_client.py`
- `M` `src/aiorch/compress/service.py`
- `M` `src/aiorch/config.py`
- `M` `src/aiorch/mcp/assets/status_app.html`
- `M` `src/aiorch/mcp/tools.py`
- `M` `src/aiorch/proxy/app.py`
- `M` `src/aiorch/proxy/dashboard.py`
- `M` `src/aiorch/proxy/engine.py`
- `M` `src/aiorch/status.py`
- `M` `src/aiorch/system/probe.py`
- `M` `src/aiorch/system/recommender.py`
- `M` `src/aiorch/system/wizard.py`
- `M` `src/aiorch/telemetry/db.py`
- `M` `src/aiorch/telemetry/usage.py`
- `M` `tests/conftest.py`
- `M` `tests/test_cache.py`
- `M` `tests/test_cli.py`
- `M` `tests/test_config.py`
- `M` `tests/test_dashboard.py`
- `M` `tests/test_mcp_server.py`
- `M` `tests/test_proxy_app.py`
- `M` `tests/test_telemetry.py`
- `M` `tests/test_usage_monitor.py`
- `M` `ui/mcp-app/src/app.ts`
- `M` `ui/mcp-app/src/template.html`
- `??` `.vscode/`
- `??` `docs/designs/phase-a2-telemetry-ui-controls.md`
- `??` `src/aiorch/system/models.py`
- `??` `tests/test_models.py`
- `??` `tests/test_status.py`

## Known Issues & Open Decisions
_None recorded._

## Immediate Next Action
Confirm with user whether to commit and push Phase A2 (keeping .vscode/ untracked) before drafting Phase A3 (llama-server / OpenAI-compatible runtime + split embed_base_url) and Spine B.

<sub>Generated by ai-wrap · state updated 2026-12-10T17:21:57.293171+00:00 · HEAD 7da674c0f1003fd3d295994c013484a17dbe54dc</sub>
