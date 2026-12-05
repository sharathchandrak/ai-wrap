# ai-wrap

Local-first AI development workflow orchestration. Provider-agnostic project state lives in your
repo (`.ai-context/`), routine context work runs on local Ollama models, and cloud calls are an
opt-in Phase 3 concern — Phases 1, 2 and 4 need **no API keys and no cloud calls**.

## Status

- **Phase 0 — scaffold:** done.
- **Phase 1 — State & Handoff Protocol:** done. `ai-wrap init`, `ai-wrap status`,
  `ai-wrap handoff update`, `ai-wrap validate`.
- **Phase 2 — Ollama compressor CLI:** done. `compress diff`, `compress log`,
  `handoff generate` (AI Diff Brief, human fields untouched), SQLite telemetry +
  ROI line in `status`, opt-in `hook install` post-commit reminder.
- **Phase 3 — OpenAI-compatible proxy, tiered routing, 429/85% failover:** done. `ai-wrap serve`
  on `127.0.0.1:8787`, `/health`, `/v1/models`, `/v1/chat/completions` (SSE + tools),
  `@local/@gemini/@claude` overrides, presets, handoff injection on provider switch.
  **This is the only phase that can talk to cloud providers** (API keys in
  `~/.ai-wrap/credentials.env`; without them the proxy is local-only).
- **Phase 4 — MCP server + status dashboard:** done. `ai-wrap mcp` (hand-rolled JSON-RPC 2.0
  stdio, zero new deps), `ai-wrap mcp config` (IDE snippets), and `http://127.0.0.1:8787/dashboard`
  with `/api/status`, `POST /api/preset`, `POST /api/cooldowns/{provider}/clear`.
- **MVP complete.** Post-MVP candidates: semantic caching, `savings_daily` aggregation,
  VS Code status-bar extension (the `/api/*` endpoints are already reusable).

Architecture decisions: [`docs/adr-001-unified-architecture.md`](docs/adr-001-unified-architecture.md).

## Install (dev)

```powershell
uv sync
uv run ai-wrap --help
```

## Use in any repository

```powershell
ai-wrap init --global        # once per machine: writes ~/.ai-wrap/config.toml (Ollama URL, model profiles)
ai-wrap init                 # inside a repo: scaffolds .ai-context/ (stack auto-detected)
ai-wrap handoff update       # refresh git-derived facts; set objective / next action
ai-wrap status               # objective, working set, staleness tripwire + local-compression ROI
ai-wrap validate             # CI/hook-friendly integrity check (exit 1 on problems)

# Phase 2 — local compression (Ollama required; no cloud, no API keys)
ai-wrap compress diff                    # uncommitted diff (git diff HEAD)
ai-wrap compress diff --staged           # staged diff
ai-wrap compress diff --ref HEAD~1..HEAD # any ref range
ai-wrap compress log build.log           # build/test log -> root causes + fix options
Get-Content build.log | ai-wrap compress log -
ai-wrap handoff generate --yes           # store an AI Diff Brief in HANDOFF.md (human fields untouched)
ai-wrap hook install                     # optional non-blocking post-commit staleness reminder

# Phase 3 — localhost proxy (OpenAI-compatible; cloud optional)
ai-wrap serve                            # http://127.0.0.1:8787 — point Cline/Continue/CLIs here
curl http://127.0.0.1:8787/health
curl http://127.0.0.1:8787/v1/models
```

Proxy behavior: routing presets `max_quality | balanced | quota_saver`; inline overrides
`@local`, `@gemini`, `@claude` (stripped before forwarding); reactive failover on HTTP
429/529 (Retry-After or 5-min cooldown) and proactive failover at 85% of a rolling 60-min
cap; compressed `HANDOFF.md` injected into the system prompt on provider switch, with
content-based dedup. Malformed JSON gets a clean 400. Telemetry (`provider_windows`,
`cooldowns`, `request_log`) stores routing/token metadata only — never payloads or keys.
Cloud providers are configured in `~/.ai-wrap/config.toml` (`[providers.*]`), with API keys
in `~/.ai-wrap/credentials.env` (`ANTHROPIC_API_KEY`, `GEMINI_API_KEY`).

# Phase 4 — MCP server + dashboard

```powershell
ai-wrap mcp                              # stdio MCP server (stdout = JSON-RPC frames only)
ai-wrap mcp config                       # ready-to-paste client config for VS Code/Cline + Antigravity
```

## Quickstart for IDE agents

**VS Code / Cline (MCP):** run `ai-wrap mcp config` inside your project, paste the printed
`mcpServers` block into your MCP config, restart the IDE. The agent can then call
`get_handoff`, `get_status`, `update_handoff`, `record_decision`, `compress_diff`,
`get_architecture`, `get_decisions` against your repo's `.ai-context/`.

**Antigravity:** same snippets (with `"type": "stdio"`) via `ai-wrap mcp config`.

**Any OpenAI-compatible client (Cline, Continue, CLI agents):** run `ai-wrap serve` and set
the provider base URL to `http://127.0.0.1:8787/v1`. Use `@local`, `@gemini`, `@claude`
inline in prompts to override routing.

**Dashboard:** open `http://127.0.0.1:8787/dashboard` while `serve` runs — preset toggle,
quota bars, cooldown countdowns with manual clear, request/compression feed, and ROI
(offload ratio, tokens kept local, estimated savings).

Compression details: noisy paths (`.ai-context/`, lockfiles, binary, `.min.*`) are excluded;
oversized diffs are truncated deterministically per file with omission notes. Responses use
Ollama's JSON-schema (`format`) mode with Pydantic validation, one corrective retry, and a
~1,200-token output budget. Every run is recorded in `.ai-context/local/telemetry.db`
(`compression_runs`). Timeouts: 3 s connect / 60 s inter-chunk read (streaming), safe for
Tailscale-remote Ollama hosts and slow cold model loads.

Machine-global config (`~/.ai-wrap/config.toml`) selects the Ollama endpoint (`localhost` or a
Tailscale IP) and the model profile (`6gb` / `12gb`). Repo config (`.ai-context/config.toml`)
holds the stack preset and per-project overrides. See ADR-001 for the full contract.

## Test

```powershell
uv run pytest
uv run ruff check .
```

All tests are offline: no Ollama server, no network, no cloud credentials required.
