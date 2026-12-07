# Architecture — {{project_name}}

> Stack preset: `{{stack}}` · Created by `ai-wrap init` on {{date}}.
> Human-owned: ai-wrap never overwrites this file after init. Keep it current —
> every AI agent (any IDE, any provider) reads this first.

## Purpose

<One paragraph: what this project does and for whom.>

## Directory Layout

<Tree of key directories and what belongs in each.>

## Conventions

- <Naming, module boundaries, formatting, error-handling patterns.>
- <Framework-specific rules, e.g. Next.js App Router conventions / Python src layout.>

## Deterministic Checks (Zero-Token Local Verification)

Run these before/after any AI-assisted change. They cost zero tokens and catch
what models miss:

{{tier0}}

## Non-Negotiable Constraints

- **Privacy:** project state and routine compression stay local. Cloud calls are
  opt-in via `ai-wrap[proxy]` with explicit API keys.
- **`.ai-context/local/`** is machine-local runtime state (SQLite telemetry, caches,
  logs) and must never be committed.
- **Handoff contract:** `SESSION_STATE.json` + `HANDOFF.md` are the cross-IDE /
  cross-provider handoff artifacts. Refresh them with `ai-wrap handoff update` (or
  MCP `update_handoff`) at every checkpoint (commit, milestone, or tool switch).
- <Project-specific "do not change" items: public APIs, DB schemas, pinned deps.>

## State & Handoff Protocol

1. **Session start:** run `ai-wrap status` (or MCP `get_handoff` / `get_architecture` / `get_decisions`).
2. **During work:** log significant choices in `.ai-context/DECISIONS.md` (append-only, or MCP `record_decision`).
3. **Checkpoint:** run `ai-wrap handoff update` (or MCP `update_handoff`) — refreshes git facts,
   appends new commits to Completed Steps, and re-renders `HANDOFF.md`. Never edit `(auto)` sections by hand.
4. **Switching IDE/provider:** hand the incoming agent `.ai-context/HANDOFF.md`,
   `.ai-context/ARCHITECTURE.md`, and `.ai-context/DECISIONS.md` (or MCP prompt `handoff_brief`).
