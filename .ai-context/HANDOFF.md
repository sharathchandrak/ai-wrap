# Handoff — ai-wrap

> Updated 2026-12-11 07:15 UTC · Branch `main` · HEAD `5ffee21` · Provider: local
> Maintained by ai-wrap. `(auto)` sections refresh via `ai-wrap handoff update`; other sections are human-owned.

## Project Identity & Stack
- **Project:** ai-wrap
- **Stack:** python
- **Machine mirror:** `.ai-context/SESSION_STATE.json` (schema v1)

## Architectural Guardrails
_None recorded._

Full records: `.ai-context/ARCHITECTURE.md`, `.ai-context/DECISIONS.md`.

## Current Objective
Ship Spine B & v0.9.0 release: opt-in AGENTS.md shim, automated VS Code .vsix CI/release pipeline, v0.9.0 docs refresh, and 7-manifest lockstep bump.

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
- [x] feat(phase-a2): scope-separated telemetry, partitioned cache v2, locked config, model controls, and UI updates (`2dffa6f`)
- [x] feat: Phase A3 - OpenAI-compatible local runtime, split embeddings & capability-gated UIs (`5ffee21`)

## Active Working Set
- `docs/designs/spine-b-distribution-and-docs.md` — Spine B technical design (7/7 EGM Goldfish PASS; Stages 1-2 implemented, pending commit)
- `src/aiorch/state/ide_sync.py` — Opt-in AGENTS.md shim target in SHIM_TARGETS alongside pure-stdlib hooks.py refresh
- `.github/workflows/release.yml` — 7-manifest lockstep guard + vsix-release GitHub Release & conditional VSCE/OVSX publish
- `extensions/vscode/package.json` — Marketplace metadata, LICENSE, 128x128 RGBA media/icon.png, recursive .vscodeignore, 0.9.0 bump
- `README.md` — User-facing v0.9.0 documentation covering Spine A & Spine B workflows

### Working tree changes (auto)
- `M` `.ai-context/ARCHITECTURE.md`
- `M` `.ai-context/DECISIONS.md`
- `M` `.github/workflows/ci.yml`
- `M` `.github/workflows/release.yml`
- `M` `CHANGELOG.md`
- `M` `README.md`
- `M` `docs/designs/verifiable-local-offload.md`
- `M` `extensions/vscode/.vscodeignore`
- `M` `extensions/vscode/README.md`
- `M` `extensions/vscode/package.json`
- `M` `plugins/antigravity/README.md`
- `M` `plugins/antigravity/plugin.json`
- `M` `pyproject.toml`
- `M` `src/aiorch/__init__.py`
- `M` `src/aiorch/cli.py`
- `M` `src/aiorch/hooks.py`
- `M` `src/aiorch/mcp/assets/status_app.html`
- `M` `src/aiorch/mcp/tools.py`
- `M` `src/aiorch/plugins/antigravity/plugin.json`
- `M` `src/aiorch/state/ide_sync.py`
- `M` `tests/test_ide_sync.py`
- `M` `tests/test_packaging.py`
- `M` `tests/test_vscode_extension.py`
- `M` `ui/mcp-app/package.json`
- `M` `ui/mcp-app/src/app.ts`
- `M` `uv.lock`
- `??` `.vscode/`
- `??` `docs/designs/spine-b-distribution-and-docs.md`
- `??` `extensions/vscode/LICENSE`
- `??` `extensions/vscode/media/`

## Known Issues & Open Decisions
_None recorded._

## Immediate Next Action
Verify CI on main and publish GitHub Release v0.9.0 to trigger PyPI + .vsix release workflow.

<sub>Generated by ai-wrap · state updated 2026-12-11T07:15:21.204605+00:00 · HEAD 5ffee219fa063859a517aa9729d85dfa4be80daa</sub>
