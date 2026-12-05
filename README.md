# ai-wrap

Local-first AI development workflow orchestration. Provider-agnostic project state lives in your
repo (`.ai-context/`), routine context work runs on local Ollama models, and cloud calls are an
opt-in Phase 3 concern — Phases 1, 2 and 4 need **no API keys and no cloud calls**.

## Status

- **Phase 0 — scaffold:** done.
- **Phase 1 — State & Handoff Protocol:** this milestone. `ai-wrap init`, `ai-wrap status`,
  `ai-wrap handoff update`, `ai-wrap validate`.
- **Phase 2 — Ollama compressor CLI:** next (`compress diff`, `compress log`, `handoff generate`).
- **Phase 3 — OpenAI-compatible proxy, tiered routing, 429/85% failover** (API keys; the only
  phase that talks to cloud providers).
- **Phase 4 — MCP server + status dashboard.**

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
ai-wrap status               # objective, working set, staleness tripwire
ai-wrap validate             # CI/hook-friendly integrity check (exit 1 on problems)
```

Machine-global config (`~/.ai-wrap/config.toml`) selects the Ollama endpoint (`localhost` or a
Tailscale IP) and the model profile (`6gb` / `12gb`). Repo config (`.ai-context/config.toml`)
holds the stack preset and per-project overrides. See ADR-001 for the full contract.

## Test

```powershell
uv run pytest
uv run ruff check .
```

All tests are offline: no Ollama server, no network, no cloud credentials required.
