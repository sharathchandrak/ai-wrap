# ai-wrap

Local-first AI development workflow orchestration. Provider-agnostic project state lives in your repository (`.ai-context/`), routine diff and log compression run locally on Ollama, and an MCP stdio server bridges subscription IDEs (`VS Code`, `Cline`, `Cursor`, `Claude Code`, `Antigravity`).

- **Core (`ai-wrap`):** 4 lightweight dependencies (`typer`, `httpx`, `pydantic`, `rich`). Zero cloud calls and zero API keys required.
- **Optional Proxy (`ai-wrap[proxy]`):** Adds `fastapi` + `uvicorn` for a loopback-only OpenAI-compatible failover gateway (`ai-wrap serve`) and local `/dashboard`.

---

## Prerequisites

- **Python** `>= 3.12`
- **Git** on `PATH`
- **[`uv`](https://docs.astral.sh/uv/)** (recommended for `uvx` / `uv tool install` and dev)
- **Ollama** *(optional; required only for `compress`, `handoff generate`, `@local` routing, and local `triage`)*:
  ```bash
  ollama pull llama3.2:latest
  ollama pull qwen2.5-coder:1.5b
  ```

---

## Install

**One-command bootstrap (detects hardware, recommends/pulls Ollama models via `llmfit` or built-in scorer, initializes `.ai-context/`, and offers per-IDE MCP wiring):**

```bash
# macOS / Linux (pass --from-git before PyPI publish, or --with-proxy for the failover proxy)
curl -fsSL https://raw.githubusercontent.com/sharathchandrak/ai-wrap/main/scripts/install.sh | sh -s -- --from-git
```

```powershell
# Windows (PowerShell 5.1+)
irm https://raw.githubusercontent.com/sharathchandrak/ai-wrap/main/scripts/install.ps1 | iex
```

**Or install directly with `uv`:**

```bash
# Run without installing globally
uvx ai-wrap --help

# Install globally on PATH (core: state, compression, MCP)
uv tool install ai-wrap

# Install with the optional localhost failover proxy & dashboard
uv tool install "ai-wrap[proxy]"
```

**From a local source checkout (dev):**

```bash
uv sync --group dev
uv run ai-wrap --help
```

---

## Quickstart

### 1. Guided machine & repository setup

```bash
ai-wrap setup                # scans GPU/RAM, picks profile (cpu|6gb|12gb|24gb) + models, inits repo, wires IDEs
ai-wrap doctor               # read-only check of OS/GPU, Ollama, llmfit, IDEs, and .ai-context/
ai-wrap init --global        # write default config.toml manually
ai-wrap init                 # inside any repo: scaffolds .ai-context/ (auto-detects stack & Tier 0 tools)
ai-wrap handoff update       # refresh git facts; set current objective & next action
ai-wrap status               # show objective, working set, staleness tripwire & local ROI
ai-wrap status --json        # machine-readable JSON (incl. daily_savings & cache ROI)
ai-wrap preset [NAME]        # view or persist routing preset (max_quality | balanced | quota_saver)
ai-wrap map [--budget 1200]  # compact structural AST/signature repo map (working-set prioritized)
ai-wrap sync-ide [--clean]   # write/clean gitignored Claude & Cursor rule shims (.git/info/exclude)
ai-wrap check --list         # list allowlisted Tier 0 checks (auto-detected toolchain or [checks])
ai-wrap check tests          # run a deterministic Tier 0 check (zero cloud tokens)
ai-wrap validate             # CI/hook integrity check (exits 1 on missing/invalid files)
```

> **Config locations:** Machine-global config lives at `~/.ai-wrap/config.toml` (Windows: `%USERPROFILE%\.ai-wrap\config.toml`). Set `AI_WRAP_HOME` to override the directory.

### 2. Local diff & log compression (zero cloud calls)

```bash
ai-wrap compress diff                    # uncommitted diff (or staged changes on 0-commit repos)
ai-wrap compress diff --staged           # staged diff (git diff --cached)
ai-wrap compress diff --ref HEAD~1..HEAD # any git ref range
ai-wrap compress diff --profile 12gb     # override model profile for one run
ai-wrap compress log build.log           # build/test log -> root causes + fix options
ai-wrap handoff generate --yes           # store an AI Diff Brief in HANDOFF.md (human fields untouched)
ai-wrap hook install                     # optional non-blocking post-commit staleness reminder

# Semantic Q&A cache (requires `ollama pull nomic-embed-text`; runs on CPU RAM on 6gb profile)
ai-wrap cache store "How is auth wired?" "JWT via middleware/auth.py"
ai-wrap cache lookup "Where is authentication handled?"
ai-wrap cache stats
```

Piping logs from stdin works cross-platform:

- **PowerShell:** `Get-Content build.log | ai-wrap compress log -`
- **bash / zsh:** `cat build.log | ai-wrap compress log -`

---

## IDE Integration via MCP (`ai-wrap mcp`)

Run `ai-wrap mcp config` inside your repository to print ready-to-paste configurations for:
- **VS Code (`.vscode/mcp.json`)** — uses top-level `"servers"` with `"type": "stdio"`
- **Cline (`cline_mcp_settings.json`)** — uses `"mcpServers"`
- **Antigravity (`mcp_config.json`)** — uses `"mcpServers"` with `"type": "stdio"`

Restart your IDE after editing. Exposed MCP surface:
- **Tools (18):** `get_handoff`, `get_architecture`, `get_decisions`, `update_handoff`, `record_decision`, `compress_diff`, `compress_log`, `get_status`, `run_tier0`, `cache_lookup`, `cache_store`, `get_repo_map`, `sync_ide`, `doctor`, `open_dashboard` (interactive MCP App with Antigravity `aux_pane` + `global` entrypoints), plus app-only controls `app_refresh_status`, `app_set_preset`, `app_clear_cooldown`.
- **Resources (5):** `ai-context://handoff`, `ai-context://architecture`, `ai-context://decisions`, `ai-context://session-state`, `ui://ai-wrap/status.html` (pre-bundled self-contained SEP-1865 MCP App; zero Node.js required at runtime).
- **Prompt (1):** `handoff_brief` (renders a compact `<ai-wrap-handoff>` block with live git delta).

An installable Antigravity plugin bundle (MCP + rules + workflow skill) also ships in [`plugins/antigravity/`](plugins/antigravity/README.md), and a VS Code status-bar extension lives in [`extensions/vscode/`](extensions/vscode/README.md).

---

## Optional Localhost Failover Proxy (`ai-wrap[proxy]`)

Start the proxy scoped to a repository (binds `127.0.0.1:8787` only):

```bash
ai-wrap serve --path /path/to/repo
```

Point any OpenAI-compatible client (Cline, Continue, CLI agents) at `http://127.0.0.1:8787/v1`, or point Anthropic-native clients such as Claude Code CLI at `ANTHROPIC_BASE_URL=http://127.0.0.1:8787` (`/v1/messages` + `/v1/messages/count_tokens`).

- **Single-repo scope:** `ai-wrap serve` loads `.ai-context/` and logs repo telemetry for the `--path` passed at startup; restart with a different `--path` when switching repositories.
- **Verify health (PowerShell 5.1):** Use `Invoke-RestMethod http://127.0.0.1:8787/health` or `curl.exe http://127.0.0.1:8787/health` (`curl` in PowerShell 5.1 aliases `Invoke-WebRequest`).
- **Dashboard:** Open `http://127.0.0.1:8787/dashboard` for routing preset toggles, rolling 60-minute quota bars, cooldown countdowns + manual clear, recent requests/compressions, and local offload metrics.

### Routing, Presets & Failover

- **Presets:** `max_quality` (cloud-first), `balanced` (deterministic heuristics + resident-aware local `triage`), `quota_saver` (local-first).
- **Inline `@tag` overrides:** Include `@local`, `@gemini`, `@claude`, or `@cloud` in your prompt (stripped before forwarding; latest user message wins).
- **Model-ID pinning:** Pass a configured provider key (`local`, `claude`, `gemini`) or its advertised model ID from `/v1/models` to pin that provider directly.
- **Failover & handoff injection:** Reactive cooldown on HTTP `429`/`529`/`5xx`/transport errors (`Retry-After` or 5 min default), proactive reroute at `85%` of rolling 60-min caps (stored globally in `~/.ai-wrap/telemetry.db`), and deduplicated `<ai-wrap-handoff>` injection on provider switch (without dirtying tracked `SESSION_STATE.json`).

---

## Configuration Reference (`~/.ai-wrap/config.toml` + `credentials.env`)

`ai-wrap init --global` writes a documented `config.toml` with active defaults and commented examples for every optional section:

```toml
default_profile = "6gb"

[ollama]
base_url = "http://localhost:11434"
connect_timeout_s = 3
read_timeout_s = 60

[profiles.6gb]
router = "llama3.2:latest"
coder = "qwen2.5-coder:1.5b"
heavy = "qwen2.5-coder:latest"
max_loaded_models = 1
keep_alive = "30m"

[routing]
preset = "balanced"         # max_quality | balanced | quota_saver
failover_threshold = 0.85
inject_handoff = true
local_fallback = true
triage = true

[providers.claude]
adapter = "anthropic"
model = "claude-sonnet-4-5"
api_key_env = "ANTHROPIC_API_KEY"
priority = 10
hourly_request_cap = 50
hourly_token_cap = 200000

[providers.gemini]
adapter = "gemini"
model = "gemini-2.5-pro"
api_key_env = "GEMINI_API_KEY"
priority = 20
hourly_request_cap = 60
hourly_token_cap = 250000
```

Place API keys in environment variables or `~/.ai-wrap/credentials.env` (`%USERPROFILE%\.ai-wrap\credentials.env` on Windows):

```dotenv
ANTHROPIC_API_KEY=sk-ant-...
GEMINI_API_KEY=AIza...
```

Repo-level overrides live in `.ai-context/config.toml` (`stack`, optional `profile`, and `[compression]` budgets).

---

## Documentation & Governance

- Architecture & locked decisions: [docs/adr-001-unified-architecture.md](docs/adr-001-unified-architecture.md)
- Security & threat model: [SECURITY.md](SECURITY.md)
- Contributing & offline test policy: [CONTRIBUTING.md](CONTRIBUTING.md)
- Release history: [CHANGELOG.md](CHANGELOG.md)
- License: [MIT](LICENSE)

## Test

```bash
uv run ruff check .
uv run pytest
```

All tests run 100% offline with zero Ollama, network, or API-key dependencies.
