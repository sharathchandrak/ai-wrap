# ai-wrap

Local-first AI development workflow orchestration. Provider-agnostic project state lives in your repository (`.ai-context/`), routine diff and log compression is deterministic-first (no LLM required), and an MCP stdio server bridges subscription IDEs (`VS Code`, `Cline`, `Cursor`, `Claude Code`, `Antigravity`, plus `AGENTS.md`-based tools).

- **Core (`ai-wrap`):** 4 lightweight dependencies (`typer`, `httpx`, `pydantic`, `rich`). Zero cloud calls and zero API keys required.
- **Optional local model enrichment:** `ollama`, an OpenAI-compatible local server such as `llama-server` (`openai_compat`), or `none` (deterministic only).
- **Optional Proxy (`ai-wrap[proxy]`):** Adds `fastapi` + `uvicorn` for a loopback-only OpenAI-compatible failover gateway (`ai-wrap serve`) and local `/dashboard`.

---

## Prerequisites

- **Python** `>= 3.12`
- **Git** on `PATH`
- **[`uv`](https://docs.astral.sh/uv/)** (recommended for `uvx` / `uv tool install` and dev)
- **A local model runtime** *(optional)*: [Ollama](https://ollama.com) or an OpenAI-compatible server such as `llama-server`. Without one, `compress`, `handoff generate`, and Tier 0 checks still work in deterministic mode. A runtime only adds a fidelity-verified summary overlay, `@local` routing, local `triage`, and semantic Q&A caching.
  ```bash
  ollama pull llama3.2:latest
  ollama pull qwen2.5-coder:1.5b
  ```

---

## Install

**One-command bootstrap (detects hardware, recommends/pulls Ollama models via `llmfit` or built-in scorer, initializes `.ai-context/`, and offers per-IDE MCP wiring):**

```bash
# macOS / Linux (add --with-proxy for the failover proxy)
curl -fsSL https://raw.githubusercontent.com/sharathchandrak/ai-wrap/main/scripts/install.sh | sh
```

```powershell
# Windows (PowerShell 5.1+)
irm https://raw.githubusercontent.com/sharathchandrak/ai-wrap/main/scripts/install.ps1 | iex
```

**Or install directly with `uv` from PyPI:**

```bash
# Run without installing globally
uvx ai-wrap --help

# Install globally on PATH (core: state, compression, MCP)
uv tool install ai-wrap

# Install with the optional localhost failover proxy & dashboard
uv tool install "ai-wrap[proxy]"
```

**Or via Homebrew / WinGet (standalone core binaries, zero Python/uv required; bundles publish starting with `v1.4.0`):**

```bash
# macOS (Apple Silicon) & Linux (x64) via Homebrew
brew install sharathchandrak/tap/ai-wrap
# Or directly from this repository's Formula/ai-wrap.rb:
# brew tap sharathchandrak/ai-wrap https://github.com/sharathchandrak/ai-wrap && brew install ai-wrap
```

```powershell
# Windows (x64) via WinGet (or download ai-wrap-<version>-windows-x64.zip from GitHub Releases)
winget install --exact --id sharathchandrak.ai-wrap
```

> **Note:** Homebrew & WinGet install the standalone core binary (`state`, `compress`, `mcp`). Add `ai-wrap[proxy]` via `uv tool install "ai-wrap[proxy]"` if you want `ai-wrap serve`.

**From a local source checkout (dev):**

```bash
uv sync --group dev
uv run ai-wrap --help
```

---

## Quickstart

### 1. Guided machine & repository setup

```bash
ai-wrap --version            # print installed ai-wrap version (-V)
ai-wrap setup                # scans GPU/RAM, picks profile (cpu|6gb|12gb|24gb) + models, inits repo, wires IDEs
ai-wrap setup --shell-guard  # turn on the opt-in split allow/ask PreToolUse shell offload hook (where ai-wrap hooks are installed)
ai-wrap setup --refresh-ide  # update MCP/hooks/plugin in IDEs ai-wrap already wired (models unchanged; --dry-run previews)
ai-wrap doctor               # read-only check of OS/GPU, local runtime, llmfit, IDEs, Antigravity plugin, and .ai-context/
ai-wrap init --global        # write default config.toml manually
ai-wrap init                 # inside any repo: scaffolds .ai-context/ (auto-detects stack & Tier 0 tools)
ai-wrap handoff update       # refresh git facts; set objective, next action, --add-guardrail/--guardrail, --working-set, --add-issue/--issue
ai-wrap status               # show objective, working set, staleness tripwire & local ROI
ai-wrap status --json        # machine-readable JSON (offload.repo / offload.global telemetry)
ai-wrap preset [NAME]        # view or persist routing preset (max_quality | balanced | quota_saver)
ai-wrap map [--budget 1200]  # compact structural AST/signature repo map (working-set prioritized)
ai-wrap check --list         # list allowlisted Tier 0 checks (auto-detected toolchain or [checks])
ai-wrap check tests          # run a deterministic Tier 0 check (zero cloud tokens)
ai-wrap run -- pytest -q     # <50ms pure-stdlib noisy-pass/diff/failure shell offload with raw captures
ai-wrap validate             # CI/hook integrity check (exits 1 on missing/invalid files)
```

> **Config locations:** Machine-global config lives at `~/.ai-wrap/config.toml` (Windows: `%USERPROFILE%\.ai-wrap\config.toml`). Set `AI_WRAP_HOME` to override the directory.

### 2. Deterministic-first diff & log compression (zero cloud calls)

`compress` always produces a deterministic skeleton (changed files, hunks, failing tests, error signatures). If a local runtime is configured, it adds a short summary overlay that is accepted only when it passes deterministic fidelity checks (grounded file paths, preserved error signatures, correct exit-code polarity, net token reduction). Otherwise `ai-wrap` falls back to the skeleton.

```bash
ai-wrap compress diff                    # uncommitted diff (or staged changes on 0-commit repos)
ai-wrap compress diff --staged           # staged diff (git diff --cached)
ai-wrap compress diff --ref HEAD~1..HEAD # any git ref range
ai-wrap compress diff --deterministic    # skip the local model; emit only the skeleton
ai-wrap compress diff --profile 12gb     # override model profile for one run
ai-wrap compress log build.log           # build/test log -> root causes + fix options
ai-wrap handoff generate --yes           # store an AI Diff Brief in HANDOFF.md (human fields untouched)
ai-wrap hook install                     # optional non-blocking post-commit staleness reminder
```

Secrets are scrubbed before output is stored. In initialized repositories, bounded captures of compress/Tier 0 runs are written under `.ai-context/local/logs/captures/`.

Piping logs from stdin works cross-platform:

- **PowerShell:** `Get-Content build.log | ai-wrap compress log -`
- **bash / zsh:** `cat build.log | ai-wrap compress log -`

### 3. Local model runtime & embeddings

```bash
ai-wrap models                                   # show configured runtime, models, and capabilities
ai-wrap models set --help                        # update router / coder / heavy model slots
ai-wrap models runtime --backend none            # deterministic only, no local LLM
ai-wrap models runtime --backend openai_compat --url http://127.0.0.1:8080   # llama-server, LM Studio, vLLM
ai-wrap models runtime --embed-backend ollama    # split embeddings: chat and embeddings on different runtimes
```

`--embed-backend` accepts `same | ollama | openai_compat | disabled`. With embeddings disabled, the semantic cache falls back to exact-only lookups.

```bash
# Semantic Q&A cache (needs an embedding model, e.g. `ollama pull nomic-embed-text`)
ai-wrap cache store --file middleware/auth.py "How is auth wired?" "JWT via middleware/auth.py"
ai-wrap cache lookup "Where is authentication handled?"   # returns fresh or soft-stale match
ai-wrap cache lookup --fresh-only "Where is auth handled?" # skip soft-stale matches
ai-wrap cache stats
```

File-scoped entries (`--file` / MCP `related_files`) use SHA-256 content hashes to stay fresh across unrelated commits and linked git worktrees (since linked worktrees share the main repository's `telemetry.db` and `semantic_cache.db`).

### 4. Switching IDEs, quota, and history

```bash
ai-wrap resume                        # sync handoff + IDE shims and print a compact resume brief
ai-wrap resume --cooldown claude --for 5h --copy   # mark a cooldown and copy the brief
ai-wrap sync-ide [--clean]            # gitignored rule shims: claude, cursor, cline (defaults)
ai-wrap sync-ide --target copilot     # opt-in: .github/copilot-instructions.md
ai-wrap sync-ide --target agents      # opt-in: AGENTS.md (Codex CLI, OpenCode, Zed, Amp, ...)
ai-wrap usage                         # multi-window quota, spend, and runaway-loop monitor
ai-wrap context                       # token footprint of .ai-context/, repo map, and IDE shims
ai-wrap context archive [--dry-run]   # archive older DECISIONS.md & completed_steps into .ai-context/archive/
ai-wrap history --help                # query, diff, restore, and prune local telemetry & handoffs
```

- **Default shims** (`claude`, `cursor`, `cline`) are created by `ai-wrap resume`. `copilot` and `agents` are written only when you request them with `--target` or `--all`.
- Shims carry an `<!-- ai-wrap:managed -->` marker, are added to `.git/info/exclude`, and are refreshed by the stop hook when git state changes. An existing hand-written `AGENTS.md` (or any unmanaged shim file) is never overwritten unless you pass `--force`.
- **Lifecycle hooks** (`ai-wrap setup`; `ai-wrap setup --shell-guard` only switches the opt-in `PreToolUse` hook where ai-wrap hooks are already installed) load warm handoff context at session start across **Antigravity**, **Claude Code**, **Cursor** (`~/.cursor/hooks.json`), and **Codex CLI** (`~/.codex/hooks.json` / `$CODEX_HOME`), and `ai-wrap setup --remove-hooks` removes ai-wrap's hook handlers and leaves your own and other tools' handlers in place (MCP server entries stay; delete the `ai-wrap` entry by hand if you no longer want it). Before changing an IDE config ai-wrap keeps an exact copy as `<file>.ai-wrap.bak` (first change) and timestamped copies of later changes (newest three). `ai-wrap hook install` adds the optional git `post-commit` staleness reminder. OpenCode and other `AGENTS.md`-compatible tools use `ai-wrap sync-ide --target agents`. Hook executions are recorded in `.ai-context/local/last_hook.json`.

---

## IDE Integration

### MCP server (`ai-wrap mcp`)

Run `ai-wrap mcp config` inside your repository to print ready-to-paste configurations for:
- **VS Code (`.vscode/mcp.json`)** — uses top-level `"servers"` with `"type": "stdio"`
- **Cline (`cline_mcp_settings.json`)** — uses `"mcpServers"`
- **Antigravity (`mcp_config.json`)** — uses `"mcpServers"` with `"type": "stdio"`

Restart your IDE after editing. Exposed MCP surface:
- **Tools (25):** 18 model-facing tools (`get_handoff`, `get_architecture`, `get_decisions`, `update_handoff`, `record_decision`, `compress_diff`, `compress_log`, `get_status`, `run_tier0`, `cache_lookup`, `cache_store`, `get_repo_map`, `sync_ide`, `doctor`, `open_dashboard`, `get_usage`, `get_context_budget`, `get_history`) plus 7 `app_*` tools that drive the interactive MCP App (status refresh, preset, cooldowns, model pickers, switch & resume).
- **Resources (5):** `ai-context://handoff`, `ai-context://architecture`, `ai-context://decisions`, `ai-context://session-state`, `ui://ai-wrap/status.html` (pre-bundled self-contained MCP App; zero Node.js required at runtime).
- **Prompt (1):** `handoff_brief` (renders a compact `<ai-wrap-handoff>` block with live git delta).

### Antigravity plugin

An installable plugin bundle (MCP + rules + workflow skill) ships in [`plugins/antigravity/`](plugins/antigravity/README.md). `ai-wrap doctor` checks whether the installed plugin's `plugin.json` version matches the CLI and flags drift after upgrades (`ai-wrap setup` refreshes it).

### VS Code extension

The `ai-wrap` VS Code extension adds a status-bar item, a proxy-free dashboard webview (preset, handoff with warm snapshot freshness & `Shell guard` badge, collapsible guardrails/working-set/issues, ROI with per-kind savings chips & durable Q&A cache counts, collapsible context budget warnings/largest items, cooldowns, switch & resume), and capability-gated local model pickers (only the runtimes and models that are actually available are offered). Download `ai-wrap-vscode-<version>.vsix` from the [GitHub Releases](https://github.com/sharathchandrak/ai-wrap/releases) page and install it:

```bash
code --install-extension ai-wrap-vscode-<version>.vsix
```

It is also published to the VS Code Marketplace and Open VSX when registry tokens are configured for a release. See [`extensions/vscode/README.md`](extensions/vscode/README.md).

---

## Optional Localhost Failover Proxy (`ai-wrap[proxy]`)

Start the proxy scoped to a repository (binds `127.0.0.1:8787` only):

```bash
ai-wrap serve --path /path/to/repo
```

Point any OpenAI-compatible client (Cline, Continue, CLI agents) at `http://127.0.0.1:8787/v1`, or point Anthropic-native clients such as Claude Code CLI at `ANTHROPIC_BASE_URL=http://127.0.0.1:8787` (`/v1/messages` + `/v1/messages/count_tokens`).

- **Single-repo scope:** `ai-wrap serve` loads `.ai-context/` and logs repo telemetry for the `--path` passed at startup; restart with a different `--path` when switching repositories.
- **Verify health (PowerShell 5.1):** Use `Invoke-RestMethod http://127.0.0.1:8787/health` or `curl.exe http://127.0.0.1:8787/health` (`curl` in PowerShell 5.1 aliases `Invoke-WebRequest`).
- **Dashboard:** Open `http://127.0.0.1:8787/dashboard` for routing preset toggles, warm snapshot freshness & `Shell guard` status, per-kind compression breakdown (`shell`/`tier0`/`diff`/`log`), durable Q&A cache counts, context budget warnings, rolling 60-minute quota bars, cooldown countdowns + manual clear, recent requests/compressions, and offload metrics. The dashboard separates **This Repo** (local work that never reached the cloud) from **All Repos** (tracked cloud usage over the last 24 hours).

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

# [setup]
# shell_guard = false               # opt-in PreToolUse auto-compression hooks (Antigravity + Claude)

[ollama]
base_url = "http://localhost:11434"
connect_timeout_s = 3
read_timeout_s = 60

# Optional local runtime (see `ai-wrap models runtime`)
# [local_runtime]
# backend = "ollama"                # ollama | openai_compat | none
# base_url = "http://127.0.0.1:8080"
# api_key_env = ""                  # env var name only; set the secret in credentials.env
# embed_backend = "same"            # same | ollama | openai_compat | disabled
# embed_base_url = ""               # optional split embedding endpoint URL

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

Provider adapters: `anthropic`, `gemini`, `ollama`, `openai_compat`.

Place API keys in environment variables or `~/.ai-wrap/credentials.env` (`%USERPROFILE%\.ai-wrap\credentials.env` on Windows):

```dotenv
ANTHROPIC_API_KEY=sk-ant-...
GEMINI_API_KEY=AIza...
```

Repo-level overrides live in `.ai-context/config.toml` (`stack`, optional `profile`, and `[compression]` budgets).

---

## Architecture & Guarantees

```text
  Subscription IDEs (Antigravity, VS Code/Cline, Cursor, Claude, Codex)
        |                               |
        | pure-stdlib hooks             | stdio JSON-RPC (25 tools, MCP App)
        v                               v
  [entrypoint.py] -----------------> [aiorch core] (4 deps: typer, httpx, pydantic, rich)
   `hook-event` / `ai-wrap run`       ├── .ai-context/        (git-tracked state + docs + archive/)
   or standalone binary               ├── .ai-context/local/  (warm_context, captures, last_hook)
   (PyInstaller: Homebrew / WinGet)   └── main repo local/    (shared telemetry.db & semantic_cache.db
                                                               across linked git worktrees)
                                            |
                                            | optional local runtime (ollama | openai_compat | none)
                                            v
                                  [ai-wrap[proxy]] (optional PyPI extra: `ai-wrap serve` + `/dashboard`)
```

- **4-dependency core:** `typer`, `httpx`, `pydantic`, `rich`. No native extensions.
- **Module isolation (`D5`):** `state/`, `compress/`, `cache/`, `telemetry/`, `system/`, `hooks.py`, and `mcp/` never import `proxy/` or `router/` and never require cloud API keys.
- **No IDE scraping (`D-0007`):** `ai-wrap` never reads private IDE databases or transcripts, and tests make zero cloud calls.
- **Offline tests:** the whole suite runs without Ollama, network access, or API keys.

## Documentation & Governance

- Architecture & locked decisions: [docs/adr-001-unified-architecture.md](docs/adr-001-unified-architecture.md) and [.ai-context/DECISIONS.md](.ai-context/DECISIONS.md)
- Frozen `1.x` machine contracts: [docs/CONTRACTS.md](docs/CONTRACTS.md)
- Roadmap & upcoming tracks: [docs/ROADMAP.md](docs/ROADMAP.md)
- Design docs: [docs/designs/](docs/designs/)
- Security & threat model: [SECURITY.md](SECURITY.md)
- Contributing & offline test policy: [CONTRIBUTING.md](CONTRIBUTING.md)
- Release history: [CHANGELOG.md](CHANGELOG.md)
- License: [MIT](LICENSE)

## Test

```bash
uv run ruff check .
uv run ruff format --check src tests
uv run pytest
uv run python scripts/e2e_lifecycle.py --strict --use-dev
uv run python scripts/bench_v1_1.py --strict
# Optional live local runtime smoke test (llama-server / LM Studio):
uv run python scripts/e2e_lifecycle.py --live-openai-compat http://127.0.0.1:8080 --use-dev
```

All tests run 100% offline with zero Ollama, network, or API-key dependencies.
