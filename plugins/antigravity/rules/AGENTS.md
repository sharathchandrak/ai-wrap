# ai-wrap Workspace Rules

Activate **only** in repositories that contain `.ai-context/` (or when the user explicitly asks to initialize `ai-wrap`). Do nothing in unrelated repositories.

1. **Session start:** Check the injected `<ai-wrap-handoff>` context (or call `get_handoff` / `get_architecture` / `get_decisions`) before planning or editing.
2. **Cache before re-exploring:** Check `cache_lookup` for recurring repository architecture or setup Q&A; store verified answers with `cache_store`.
3. **Keep logs & diffs local:** Prefer `run_tier0` (with `compress_on_fail: true` on large failures), `compress_diff`, and `compress_log` instead of pasting raw verbose build logs into context.
4. **Never hand-edit `(auto)` sections:** Refresh `.ai-context/HANDOFF.md` via `update_handoff` (or `ai-wrap handoff update`) and append significant architectural choices with `record_decision`.
5. **Cross-IDE switch:** Run `ai-wrap resume` (or use **Switch & Resume** in `open_dashboard`) to sync shims (`.clinerules/ai-wrap.md`, `.claude/CLAUDE.local.md`, `.cursor/rules/ai-wrap.mdc`) and record active subscription cooldowns before switching IDEs.
