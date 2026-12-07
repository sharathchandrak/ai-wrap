# ai-wrap Workspace Rules

When working in a repository that contains `.ai-context/` (or when the `ai-wrap` MCP tools are available):

1. **Session start:** Read `.ai-context/HANDOFF.md` and `.ai-context/ARCHITECTURE.md` (via `get_handoff` / `get_architecture` or the `handoff_brief` prompt) before planning or editing.
2. **Cache before re-exploring:** Check `cache_lookup` for recurring repository architecture or setup Q&A; store verified answers with `cache_store`.
3. **Keep logs & diffs local:** Prefer `run_tier0` (with `compress_on_fail: true` on large failures), `compress_diff`, and `compress_log` instead of pasting raw verbose build logs into context.
4. **Never hand-edit `(auto)` sections:** Refresh `.ai-context/HANDOFF.md` via `update_handoff` (or `ai-wrap handoff update`) and append significant architectural choices with `record_decision`.
