# Decisions — {{project_name}}

ADR-lite log. Purpose: prevent a newly switched-in model or IDE from reverting prior
work because it cannot see *why* a choice was made. Add one entry per significant
decision (MCP `record_decision` or by hand); supersede an entry with a new one rather
than editing it. `ai-wrap context archive` moves old entries to
`.ai-context/archive/DECISIONS-archive.md`.

Format:

```
## D-NNNN — <short title>
- Date: YYYY-MM-DD
- Status: proposed | accepted | superseded by D-MMMM
- Decision: <what was decided>
- Rationale: <why, including alternatives rejected>
- Consequences: <what this constrains going forward>
```

---

## D-0001 — Adopt the ai-wrap state & handoff protocol

- Date: {{date}}
- Status: accepted
- Decision: Project state lives in `.ai-context/` (tracked markdown + JSON) with
  machine-local telemetry in `.ai-context/local/` (gitignored). Handoffs between
  IDEs/providers use `HANDOFF.md` + `SESSION_STATE.json`, refreshed via
  `ai-wrap handoff update` at every checkpoint.
- Rationale: eliminates manual context reconstruction when switching between
  AI IDEs and CLI agents (VS Code, Cline, Cursor, Claude Code, Antigravity, etc.);
  keeps project memory provider-agnostic and diff-able in git; zero cloud calls required.
- Consequences: all agents must read `HANDOFF.md` before acting and must not
  edit auto-generated sections by hand.
