# Handoff — ai-wrap

> Updated 2026-12-12 16:33 UTC · Branch `release/v1.3.1` · HEAD `e0c0f2a` · Provider: local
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
- Keep main clean; develop all feature work in a separate git worktree, open a GitHub PR, and merge only after CI checks and review pass (never force-merge or push feature work directly to main).

Full records: `.ai-context/ARCHITECTURE.md`, `.ai-context/DECISIONS.md`.

## Current Objective
Release v1.3.1: Cycle 6 live dogfood tuning (PowerShell/PreToolUse, noisy-pass parsers, cross-IDE resume & warning polish).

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
- [x] feat: v0.9.1 — CLI/doctor polish, Node 24 CI + format gate, and docs/roadmap refresh (`7dd9602`)
- [x] docs(roadmap): queue v0.9.2 setup and recommender UX guards (`d7673f9`)
- [x] fix(setup): guard non-repo workspace prompts and filter base completion models (`2ea19df`)
- [x] chore: release v0.9.2 — setup/recommender UX guards and Marketplace/Open VSX auto-publish (`cb290c8`)
- [x] feat(track-2): add Cursor/Codex lifecycle hooks and OpenAI-compat E2E harness (`2757613`)
- [x] feat(track-3): tune multi-ecosystem compression and freeze 1.x contracts (`d6435bb`)
- [x] chore: release v1.0.0 — editable handoff staging, multi-IDE hooks, openai_compat E2E, and frozen 1.x contracts (`aa4d937`)
- [x] chore: release v1.0.1 — Tier 0 savings credit, actionable offload rules, and Switch & Cooldown UX (`acdc738`)
- [x] feat(telemetry): add AI_WRAP_NO_TELEMETRY opt-out and history prune --metrics-only (`e6ef26f`)
- [x] docs: add v1.1 zero-click context engine spec and Cycle 1 plan (`b28a426`)
- [x] feat(repomap): add hotness ranking, untracked files, and Lstart-Lend anchors (`63fc9c3`)
- [x] feat(state): add lock-guarded warm mid-feature context builder (`81aa2e2`)
- [x] feat(hooks,brief): inject warm mid-feature context in SessionStart, Stop, and Cline shim (`f01a77a`)
- [x] feat(tier0): collapse captured noisy passing runs and record capture excerpts (`684b0e2`)
- [x] fix(cycle-1): force warm refresh in save_state, re-check inside lock, and fail-open on ValueError paths (`ef0cb09`)
- [x] docs: add v1.1 Cycle 2 shell-offload and benchmark plan (`fee4a59`)
- [x] feat(compress): add pure-stdlib shell_runner and decouple captures (`17c655b`)
- [x] feat(compress): add volatile-only template failure folding in skeleton (`f55fdec`)
- [x] feat(hooks): add split allow/ask PreToolUse shell guard (`e3731c5`)
- [x] fix(hooks): harden PreToolUse against comments, ruff clusters, and flag quoting (`4850023`)
- [x] feat(setup): add persistent opt-in --shell-guard PreToolUse wiring (`a619bef`)
- [x] feat(bench): add Cycle 1/2 live benchmark script and update v1.1 docs (`109c0fb`)
- [x] chore: release v1.1.0 — zero-click warm resume, <50ms ai-wrap run, and opt-in PreToolUse shell guard (`b8c45f8`)
- [x] fix(hooks): emit decision=allow passthrough on Antigravity PreToolUse bailout and error (`8930997`)
- [x] chore: release v1.1.1 — fix Antigravity PreToolUse bailout passthrough (`53b7586`)
- [x] feat(state): share telemetry.db and semantic_cache.db across linked git worktrees (`ea355a8`)
- [x] feat(cycle4): durable file-scoped Q&A cache, anti-starvation repomap, and clean-HEAD warm context (`9c64b8b`)
- [x] chore: release v1.2.0 — worktree-shared telemetry/cache, durable Q&A cache, repomap & warm-context fixes (`d0d93f3`)
- [x] feat(cycle5): add observability status projections and 3-surface UI polish (`3094d3c`)

## Active Working Set
_None recorded._

### Working tree changes (auto)
- `M` `.ai-context/ARCHITECTURE.md`
- `M` `CHANGELOG.md`
- `M` `docs/ROADMAP.md`
- `M` `extensions/vscode/package.json`
- `M` `plugins/antigravity/plugin.json`
- `M` `pyproject.toml`
- `M` `src/aiorch/__init__.py`
- `M` `src/aiorch/mcp/assets/status_app.html`
- `M` `src/aiorch/plugins/antigravity/plugin.json`
- `M` `tests/test_packaging.py`
- `M` `ui/mcp-app/package.json`
- `M` `ui/mcp-app/src/app.ts`
- `M` `uv.lock`

## Known Issues & Open Decisions
_None recorded._

## Immediate Next Action
Merge v1.3.1 release PR after CI passes, publish v1.3.1 GitHub Release/PyPI/VSIX, upgrade local CLI & refresh Antigravity plugin, and evaluate Track 1 (Homebrew/Winget) or next dogfood priorities.

<sub>Generated by ai-wrap · state updated 2026-12-12T16:33:37.532894+00:00 · HEAD e0c0f2a7baa64029336e8407183355498f7abd24</sub>
