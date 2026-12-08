# Architecture — ai-wrap

> Stack preset: `python` · Updated for v0.6.0.
> Human-owned: ai-wrap never overwrites this file after init. Keep it current —
> every AI agent (any IDE, any provider) reads this first.

## Purpose

`ai-wrap` is a local-first AI development workflow orchestration layer that keeps project
state provider-agnostic in git-tracked `.ai-context/`, offloads diff and build-log
compression to local Ollama models, exposes repo context and local tools to IDEs over a
zero-cloud MCP stdio server, and optionally provides a loopback OpenAI-compatible failover
proxy (`ai-wrap[proxy]`) for API-key workloads.

## Directory Layout

```text
ai-wrap/
├── pyproject.toml                 # uv/hatchling metadata; core (4 deps) + optional [proxy] extra
├── docs/adr-001-unified-architecture.md
├── .github/workflows/             # Cross-platform CI matrix + PyPI Trusted Publishing
├── src/aiorch/
│   ├── cli.py                     # Typer CLI entrypoint (`ai-wrap`)
│   ├── config.py                  # Global/repo TOML loading, validation, atomic writes, preset patching
│   ├── status.py                  # Shared status/ROI aggregation for MCP get_status & /api/status
│   ├── state/                     # .ai-context/ schema, gitinfo (D9), store, brief, tier0, repomap, ide_sync
│   ├── compress/                  # Diff/log filtering, Ollama streaming/embed client, JSON-schema compressors
│   ├── cache/                     # Zero-dep SQLite cosine Q&A cache (nomic-embed-text, HEAD-scoped)
│   ├── telemetry/                 # SQLite WAL: repo request_log/compression_runs/savings_daily + global quotas
│   ├── mcp/                       # Zero-dep JSON-RPC 2.0 stdio server (18 tools, 5 resources, 1 prompt) + assets/status_app.html
│   ├── system/                    # Cross-platform hardware probe, llmfit/builtin recommender, doctor, setup, IDE wiring
│   ├── router/                    # Heuristic + @tag + resident-aware 6 GB VRAM triage (for [proxy])
│   └── proxy/                     # Optional FastAPI localhost proxy, OpenAI + Anthropic /v1/messages ingress, dashboard
├── scripts/                       # 1-line OS bootstrap installers (install.sh, install.ps1)
├── ui/mcp-app/                    # TypeScript/esbuild source for pre-bundled ui://ai-wrap/status.html
├── extensions/vscode/             # VS Code status-bar extension (proxy + CLI fallback)
├── plugins/antigravity/           # Antigravity plugin bundle (MCP, rules, workflow skill)
└── tests/                         # 100% offline pytest suite (httpx.MockTransport + TestClient)
```

## Conventions

- **Python `>= 3.12`** with `from __future__ import annotations`, Ruff (`E,F,I,UP,B,C90`, line-length `120`), and PEP 561 `py.typed`.
- **Offline tests only:** `tests/` never hits network, Ollama, or real `~/.ai-wrap/` (`isolated_global_home` + `httpx.MockTransport`).
- **Windows-first safety:** Always close `NamedTemporaryFile` before `os.replace`, write git hooks with `newline="\n"`, and force UTF-8/`\n` on stdio frames.

## Deterministic Checks (Zero-Token Local Verification)

Run these before/after any AI-assisted change. They cost zero tokens and catch
what models miss:

- **Lint & Complexity:** `uv run ruff check .`
- **Tests:** `uv run pytest`
- **Context Integrity:** `uv run ai-wrap validate`

## Non-Negotiable Constraints

- **D5 Subscription Boundary:** `state/`, `compress/`, `cache/`, `mcp/`, `telemetry/`, and `system/` must **never** import from `proxy/` or `router/`, and must never require cloud API keys.
- **D9 Fixed Point:** `.ai-context/`-only commits are excluded from staleness checks (`:(exclude).ai-context/`).
- **`.ai-context/local/`** is machine-local runtime state (SQLite telemetry, caches, logs) and must never be committed.
- **Metadata-only telemetry:** SQLite tables never store prompts, message payloads, diffs, or API keys.
- **Human ownership:** `ARCHITECTURE.md`, `DECISIONS.md`, and human-owned fields of `SESSION_STATE.json` are never silently overwritten.
- **Practical viability (D-0007):** Every feature must pass a no-nonsense developer viability check — passive/zero-token observability (no fragile IDE-internal scraping or token-burning agent bookkeeping), no double-entry busywork, and clear daily-driver value.

## State & Handoff Protocol

1. **Session start:** run `ai-wrap status` (or MCP `get_handoff` / `get_architecture` / `get_decisions`).
2. **During work:** log significant choices in `.ai-context/DECISIONS.md` (append-only, or MCP `record_decision`).
3. **Checkpoint:** run `ai-wrap handoff update` (or MCP `update_handoff`) — refreshes git facts, appends new commits, and re-renders `HANDOFF.md`. Never edit `(auto)` sections by hand.
4. **Switching IDE/provider:** hand the incoming agent `.ai-context/HANDOFF.md`, `.ai-context/ARCHITECTURE.md`, and `.ai-context/DECISIONS.md` (or MCP prompt `handoff_brief`).
