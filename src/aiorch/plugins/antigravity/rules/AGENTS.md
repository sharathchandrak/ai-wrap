# ai-wrap Workspace Rules

Activate **only** in repositories that contain `.ai-context/` (or when the user explicitly asks to initialize `ai-wrap`). Do nothing in unrelated repositories.

1. **Session start:** Check the injected `<ai-wrap-handoff>` context (or call `get_handoff` / `get_architecture` / `get_decisions`) before planning or editing.
2. **Cache before re-exploring:** Before broad file exploration on recurring repository architecture or setup questions, query `cache_lookup` (or `ai-wrap cache lookup "<question>"`); store stable verified answers with `cache_store` (or `ai-wrap cache store`).
3. **Keep checks, logs & diffs local:** Run allowlisted lint/format/test checks via `run_tier0` (with `compress_on_fail: true` on failing runs) or `ai-wrap check <name>`, use `ai-wrap run -- <cmd>` for ad-hoc test/lint/diff commands instead of raw shell loops, and distill large diffs/logs with `compress_diff`/`compress_log` or `ai-wrap compress diff|log` instead of pasting verbose output into context.
4. **Never hand-edit `(auto)` sections:** Refresh `.ai-context/HANDOFF.md` via `update_handoff` (or `ai-wrap handoff update`) and append significant architectural choices with `record_decision`.
5. **Cross-IDE switch:** Run `ai-wrap resume` (or use **Switch & Resume** in `open_dashboard`) to sync shims (`.clinerules/ai-wrap.md`, `.claude/CLAUDE.local.md`, `.cursor/rules/ai-wrap.mdc`) and record active subscription cooldowns before switching IDEs.
