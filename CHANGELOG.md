# Changelog

All notable changes to `ai-wrap` are documented in this file.

## [0.2.0] — 2026-12-07

### Added
- **Optional `[proxy]` extra:** Moved `fastapi` and `uvicorn` out of core dependencies into `ai-wrap[proxy]` so core `.ai-context/` + Ollama compression + MCP installs require only 4 dependencies (`typer`, `httpx`, `pydantic`, `rich`).
- **MCP Pull-Forward & Hardening:** Added `compress_log` tool, `prompts/list` + `prompts/get` (`handoff_brief`), `ToolAnnotations` (`readOnlyHint`/`destructiveHint`/`idempotentHint`/`openWorldHint`), extended `update_handoff` (`append_known_issues`, `guardrails`, `active_working_set`, `no_commits`), strict `-32602`/`-32002`/`-32603` JSON-RPC handling, and forced UTF-8/`\n` stdio streams on Windows.
- **6 GB VRAM Resident-Aware Triage:** Added Ollama `/api/ps` `loaded_models()` check and `num_gpu` option so `max_loaded_models <= 1` profiles skip cold swaps or reuse already-loaded coder models.
- **CLI & Stack Improvements:** Added `--profile` flag across `compress`, `handoff generate`, and `serve`; added `Stack.GENERIC` auto-detection fallback; added VS Code `.vscode/mcp.json` (`"servers"`), Cline, and Antigravity snippets in `ai-wrap mcp config`; added `py.typed`, `LICENSE`, `CONTRIBUTING.md`, `SECURITY.md`, and GitHub Actions CI + PyPI Trusted Publishing workflows.

### Fixed
- **Rolling 60-minute quota & streaming metering:** Replaced top-of-hour `provider_windows` buckets with true trailing 60-minute `quota_events` in `~/.ai-wrap/telemetry.db` (charging HTTP 200 only); injected `stream_options={"include_usage": True}` on OpenAI-compatible streams; logged aborted streams as `502` instead of `200`.
- **Proxy security & concurrency:** Added loopback `Host` header allowlist, `Origin`/`Sec-Fetch-Site` CSRF checks on `/api/*` mutations, `anyio.to_thread.run_sync` off-loop execution, adapter `lifespan` cleanup, and XSS/a11y hardening on `/dashboard`.
- **Anthropic & failover correctness:** Coalesced consecutive `role="tool"` turns, mapped `developer` and `stop_sequences`, counted `cache_*` input tokens, handled SSE `error` events and invalid HTTP 200 JSON (`502`), skipped missing-key cloud adapters instead of 401 aborts, pinned `/v1/models` model IDs, and kept `active_provider` out of git-tracked `SESSION_STATE.json`.
- **Storage, Windows & compression safety:** Section-scoped TOML patching with `tomllib` verification in `set_global_preset`, Windows-safe closed-file `atomic_write_text`, thread-safe SQLite WAL init + `busy_timeout=10000`, `status.py` connection-leak & Phase-2 DB fixes, LF-only worktree-aware git hooks, `--ref` flag-injection guard, 0-commit repo diff support, nested monorepo lockfile filtering, and risk-ranked diff truncation.

## [0.1.0] — 2026-12-05

### Added
- Initial MVP across Phases 0–4: `.ai-context/` state & handoff protocol (`init`, `status`, `handoff update`, `validate`), local Ollama diff/log compression CLI (`compress diff`, `compress log`, `handoff generate`, `hook install`), OpenAI-compatible localhost proxy (`serve`), and JSON-RPC 2.0 stdio MCP server + `/dashboard`.
