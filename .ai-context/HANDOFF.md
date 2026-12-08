# Handoff — ai-wrap

> Updated 2026-12-08 15:05 UTC · Branch `main` · HEAD `e148732` · Provider: local
> Maintained by ai-wrap. `(auto)` sections refresh via `ai-wrap handoff update`; other sections are human-owned.

## Project Identity & Stack
- **Project:** ai-wrap
- **Stack:** python
- **Machine mirror:** `.ai-context/SESSION_STATE.json` (schema v1)

## Architectural Guardrails
_None recorded._

Full records: `.ai-context/ARCHITECTURE.md`, `.ai-context/DECISIONS.md`.

## Current Objective
Release ai-wrap v0.8.0 (deterministic hooks, Cline shim, cross-IDE resume)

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

## Active Working Set
_None recorded._

### Working tree changes (auto)
- `M` `.ai-context/DECISIONS.md`
- `M` `.github/workflows/release.yml`
- `M` `CHANGELOG.md`
- `M` `extensions/vscode/package.json`
- `M` `plugins/antigravity/plugin.json`
- `M` `plugins/antigravity/rules/AGENTS.md`
- `M` `plugins/antigravity/skills/ai-wrap-workflow/SKILL.md`
- `M` `pyproject.toml`
- `M` `src/aiorch/__init__.py`
- `M` `src/aiorch/cli.py`
- `M` `src/aiorch/cli_monitors.py`
- `M` `src/aiorch/compress/filtering.py`
- `M` `src/aiorch/compress/ollama_client.py`
- `M` `src/aiorch/config.py`
- `M` `src/aiorch/mcp/assets/status_app.html`
- `M` `src/aiorch/mcp/tools.py`
- `M` `src/aiorch/state/brief.py`
- `M` `src/aiorch/state/gitinfo.py`
- `M` `src/aiorch/state/ide_sync.py`
- `M` `src/aiorch/state/store.py`
- `M` `src/aiorch/state/tier0.py`
- `M` `src/aiorch/status.py`
- `M` `src/aiorch/system/ide_wire.py`
- `M` `src/aiorch/system/wizard.py`
- `M` `src/aiorch/telemetry/db.py`
- `M` `tests/test_filtering.py`
- `M` `tests/test_ide_sync.py`
- `M` `tests/test_mcp_server.py`
- `M` `tests/test_ollama_client.py`
- `M` `tests/test_packaging.py`
- `M` `tests/test_vscode_extension.py`
- `M` `ui/mcp-app/package.json`
- `M` `ui/mcp-app/src/app.ts`
- `M` `ui/mcp-app/src/template.html`
- `??` `plugins/antigravity/hooks.json`
- `??` `src/aiorch/entrypoint.py`
- `??` `src/aiorch/hooks.py`
- `??` `src/aiorch/plugins/`
- `??` `src/aiorch/system/clipboard.py`
- `??` `tests/test_hooks.py`
- `??` `tests/test_resume.py`

## Known Issues & Open Decisions
_None recorded._

## Immediate Next Action
Verify v0.8.0 on PyPI and optionally install Antigravity hooks plugin

## AI Diff Brief (auto)
**Intent:** Add Phase 2 compression

**Key changes:**
- `src/aiorch/cli.py` - wire compress commands

**Risks:**
- _None reported._

**Verify with:** uv run pytest

**Input filtering:** truncated README.md (27 lines) to fit input budget; truncated docs/adr-001-unified-architecture.md (40 lines) to fit input budget; truncated src/aiorch/cli.py (161 lines) to fit input budget; truncated src/aiorch/compress/diff_compressor.py (89 lines) to fit input budget; truncated src/aiorch/compress/filtering.py (110 lines) to fit input budget; truncated src/aiorch/compress/log_compressor.py (67 lines) to fit input budget; truncated src/aiorch/compress/ollama_client.py (175 lines) to fit input budget; truncated src/aiorch/compress/schemas.py (44 lines) to fit input budget; truncated src/aiorch/compress/service.py (10 lines) to fit input budget; truncated src/aiorch/config.py (4 lines) to fit input budget; truncated src/aiorch/state/store.py (2 lines) to fit input budget; truncated src/aiorch/telemetry/db.py (74 lines) to fit input budget; truncated tests/conftest.py (34 lines) to fit input budget; truncated tests/test_compress_cli.py (86 lines) to fit input budget; truncated tests/test_filtering.py (60 lines) to fit input budget; truncated tests/test_ollama_client.py (85 lines) to fit input budget; truncated tests/test_telemetry.py (4 lines) to fit input budget

<sub>Generated by ai-wrap · state updated 2026-12-08T15:05:17.851108+00:00 · HEAD e1487320579c40e22da0c848722fa50cb2214b68</sub>
