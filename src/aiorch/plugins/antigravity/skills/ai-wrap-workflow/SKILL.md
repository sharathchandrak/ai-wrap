---
name: ai-wrap-workflow
description: Use ai-wrap MCP tools and CLI to maintain .ai-context/ handoffs, run local Tier 0 checks, compress diffs/logs via Ollama, and query/populate the local semantic Q&A cache.
---

# ai-wrap Workflow

Use this workflow in repositories managed by `.ai-context/` to preserve context across IDEs/models and minimize cloud token burn.

## 1. Session Start
1. Call `get_handoff` (or use prompt `handoff_brief`) to read the current objective, active working set, staleness count, and immediate next action.
2. Call `get_architecture` and `get_decisions` before changing conventions or public contracts.
3. If the repo does not yet have `.ai-context/`, run `ai-wrap init` in the repo root.

## 2. During Work (Local Offload)
- **Interactive status & controls:** Call `open_dashboard` to view handoff freshness, ROI/daily savings, routing preset switcher, and provider cooldown controls via the interactive MCP App UI (`ui://ai-wrap/status.html`).
- **Structural codebase overview:** Call `get_repo_map(budget_tokens=1200, prefix=...)` to get an AST/signature map prioritized by `active_working_set` before reading many files.
- **Sync IDE rule shims:** Call `sync_ide` (or run `ai-wrap sync-ide`) to keep `.claude/CLAUDE.local.md`, `.cursor/rules/ai-wrap.mdc`, and `.clinerules/ai-wrap.md` fresh inside `.git/info/exclude`.
- **Recurring repo Q&A:** Call `cache_lookup(question=...)` before re-scanning files; after answering a stable architectural question, call `cache_store(question=..., answer=..., related_files=[...])` so answers stay fresh across unrelated commits.
- **Deterministic checks:** Call `run_tier0(check="list")` to see allowlisted checks, then `run_tier0(check="lint")` / `run_tier0(check="tests", compress_on_fail=True)`.
- **Ad-hoc shell commands:** Run `ai-wrap run -- <cmd>` for `<50ms` deterministic offload of ad-hoc test, lint, or `git diff` commands instead of dumping raw shell floods into context.
- **Large diffs or logs:** Call `compress_diff` or `compress_log` to distill changes and stack traces locally via Ollama.

## 3. Checkpoints & Cross-IDE Resume
- **Significant design choice:** Call `record_decision(title=..., decision=..., rationale=..., consequences=...)`.
- **Before ending or switching IDEs/providers:** Call `update_handoff` or run `ai-wrap resume --copy` (optionally `--distill` or `--cooldown <subscription> --for 5h`) to sync IDE shims and copy a compact resume brief.
- **Verify:** Run `ai-wrap validate` (or `run_tier0`) before committing.
