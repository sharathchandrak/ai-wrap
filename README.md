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
```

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
