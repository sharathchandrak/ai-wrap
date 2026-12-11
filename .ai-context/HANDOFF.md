# Handoff — ai-wrap

> Updated 2026-12-11 08:54 UTC · Branch `main` · HEAD `ffddacb` · Provider: local
> Maintained by ai-wrap. `(auto)` sections refresh via `ai-wrap handoff update`; other sections are human-owned.

## Project Identity & Stack
- **Project:** ai-wrap
- **Stack:** python
- **Machine mirror:** `.ai-context/SESSION_STATE.json` (schema v1)

## Architectural Guardrails
- Keep the 4-dependency pure-Python core (typer, httpx, pydantic, rich); optional proxy stays in [proxy].
- Enforce D5 module isolation: state/, compress/, cache/, telemetry/, system/, hooks.py, and mcp/ never import proxy/ or router/.
- Honor D-0007: passive zero-token observability only; never scrape private IDE databases; offline tests only.
- Keep src/aiorch/hooks.py 100% pure-stdlib, fail-open (exit 0), and zero-SQLite-write.

Full records: `.ai-context/ARCHITECTURE.md`, `.ai-context/DECISIONS.md`.

## Current Objective
Ship v0.9.1: Handoff card sub-sections across 3 UIs, CLI --version & handoff list flags, doctor Antigravity plugin sync check, Node 24 CI + Ruff format gate, and docs/roadmap refresh.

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
- [x] feat(spine-b): v0.9.0 — opt-in AGENTS.md shim, .vsix CI/release automation, and docs refresh (`00aa34d`)
- [x] test: make _replace_with_budget retry test deterministic with fake clock (`a216dc3`)
- [x] feat(ui): surface handoff guardrails, working set, and known issues across dashboards (`ffddacb`)

## Active Working Set
- `src/aiorch/cli.py` — CLI --version/-V and handoff update list flags
- `src/aiorch/system/wizard.py` — doctor Antigravity plugin version drift check
- `.github/workflows/ci.yml` — Node 24 action majors and Ruff format CI gate
- `.github/workflows/release.yml` — Node 24 action majors for PyPI and .vsix release
- `docs/ROADMAP.md` — Shipped milestones and queued incremental tracks
- `.ai-context/ARCHITECTURE.md` — Updated v0.9.1 flows, constraints, and status diagrams

### Working tree changes (auto)
- `M` `.ai-context/ARCHITECTURE.md`
- `M` `.github/workflows/ci.yml`
- `M` `.github/workflows/release.yml`
- `M` `CHANGELOG.md`
- `M` `README.md`
- `M` `extensions/vscode/package.json`
- `M` `plugins/antigravity/plugin.json`
- `M` `pyproject.toml`
- `M` `src/aiorch/__init__.py`
- `M` `src/aiorch/cli.py`
- `M` `src/aiorch/mcp/assets/status_app.html`
- `M` `src/aiorch/mcp/server.py`
- `M` `src/aiorch/plugins/antigravity/plugin.json`
- `M` `src/aiorch/state/context_budget.py`
- `M` `src/aiorch/state/store.py`
- `M` `src/aiorch/system/ide_wire.py`
- `M` `src/aiorch/system/wizard.py`
- `M` `tests/test_anthropic_ingress.py`
- `M` `tests/test_cli.py`
- `M` `tests/test_packaging.py`
- `M` `tests/test_setup_wizard.py`
- `M` `tests/test_store.py`
- `M` `ui/mcp-app/package.json`
- `M` `ui/mcp-app/src/app.ts`
- `M` `uv.lock`
- `??` `docs/ROADMAP.md`

## Known Issues & Open Decisions
_None recorded._

## Immediate Next Action
Verify offline gates, push to main, verify green CI, and publish GitHub Release v0.9.1.

<sub>Generated by ai-wrap · state updated 2026-12-11T08:54:02.166899+00:00 · HEAD ffddacb9a837df692fdec9df2a9c0187a8afdc41</sub>
