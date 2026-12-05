# Architecture — ai-wrap

> Stack preset: `python` · Created by `ai-wrap init` on 2026-12-05.
> Human-owned: ai-wrap never overwrites this file after init. Keep it current —
> every AI agent (any IDE, any provider) reads this first.

## Purpose

<One paragraph: what this project does and for whom.>

## Directory Layout

<Tree of key directories and what belongs in each.>

## Conventions

- <Naming, module boundaries, formatting, error-handling patterns.>
- <Framework-specific rules, e.g. Next.js App Router conventions / Python src layout.>

## Tier 0 — Deterministic Tooling

Run these before/after any AI-assisted change. They cost zero tokens and catch
what models miss:

- **Lint:** `uv run ruff check .`
- **Format:** `uv run ruff format .`
- **Tests:** `uv run pytest`

## Non-Negotiable Constraints

- **Privacy:** project state and routine code generation stay local. Only pruned,
  high-signal context may go to cloud endpoints (Phase 3, opt-in, API keys only).
- **`.ai-context/local/`** is machine-local runtime state (SQLite telemetry, caches,
  logs) and must never be committed.
- **Handoff contract:** `SESSION_STATE.json` + `HANDOFF.md` are the cross-IDE /
  cross-provider handoff artifacts. Refresh them with `ai-wrap handoff update` at
  every checkpoint (commit, milestone, or before switching tools).
- <Project-specific "do not change" items: public APIs, DB schemas, pinned deps.>

## State & Handoff Protocol

1. **Session start:** `ai-wrap status` — read objective, working set, blockers.
2. **During work:** log significant choices in `DECISIONS.md` (append-only).
3. **Checkpoint:** `ai-wrap handoff update` — refreshes git facts, appends new
   commits to Completed Steps, re-renders `HANDOFF.md`.
4. **Switching IDE/provider:** hand the incoming agent `HANDOFF.md` +
   `ARCHITECTURE.md` + `DECISIONS.md`. No other context should be needed to resume.
