# Handoff — ai-wrap

> Updated 2026-12-11 13:01 UTC · Branch `main` · HEAD `426454c` · Provider: local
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
Track 2 (multi-IDE Cursor/Codex hooks + OpenAI-compat E2E) implemented on main; ready for v0.9.3 or Track 3.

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

## Active Working Set
- `src/aiorch/hooks.py` — Pure-stdlib Cursor/Codex lifecycle hook formats and loop_count guard
- `src/aiorch/system/probe.py` — Detect Codex CLI (~/.codex, CODEX_HOME, codex binary)
- `src/aiorch/system/ide_wire.py` — Idempotent wire_cursor_hooks, wire_codex_hooks, and remove_ide_hooks
- `src/aiorch/system/wizard.py` — Setup & --remove-hooks support for Cursor and Codex CLI
- `scripts/e2e_lifecycle.py` — Phase 8 loopback openai_compat stub + split embeddings + multi-IDE hook checks + --live-openai-compat
- `docs/ROADMAP.md` — Marked Track 2 implemented on main

### Working tree changes (auto)
- `M` `.ai-context/ARCHITECTURE.md`
- `M` `.ai-context/DECISIONS.md`
- `M` `CHANGELOG.md`
- `M` `README.md`
- `M` `docs/ROADMAP.md`
- `M` `scripts/e2e_lifecycle.py`
- `M` `src/aiorch/hooks.py`
- `M` `src/aiorch/system/ide_wire.py`
- `M` `src/aiorch/system/probe.py`
- `M` `src/aiorch/system/wizard.py`
- `M` `tests/test_hooks.py`
- `M` `tests/test_probe.py`
- `M` `tests/test_setup_wizard.py`

## Known Issues & Open Decisions
_None recorded._

## Immediate Next Action
Review Track 2 diff and either tag v0.9.3 or proceed to Track 3 (compression tuning & v1.0.0 contract freeze).

<sub>Generated by ai-wrap · state updated 2026-12-11T13:01:57.809627+00:00 · HEAD 426454c489c9d6b753a729b2c8bc3b8e81a61ff7</sub>
