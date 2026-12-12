# ADR-001 — Unified Architecture: ai-wrap

**Status:** Accepted (approved by project owner; historical Phase 0–5B baseline — see [`docs/CONTRACTS.md`](CONTRACTS.md) and [`.ai-context/ARCHITECTURE.md`](../.ai-context/ARCHITECTURE.md) for `v0.9`–`v1.3.1`) · **Date:** 2026-12-05
**Supersedes:** overlapping sections of the two source specifications —
*AI Development Workflow Orchestration — Strategy & MVP Blueprint* (Doc 1) and
*Hybrid AI Development Workflow & Orchestration Strategy* (Doc 2).

## 1. Reconciliation of the source documents

Both documents describe the same system: a local-first control plane that keeps
project state provider-agnostic, offloads routine work to local models, and
reserves frontier cloud models for high-leverage reasoning. They differ only in
naming and emphasis; resolutions:

| Concept | Doc 1 | Doc 2 | Resolution |
|---|---|---|---|
| State directory | `.orchestrator/` or SQLite | `.ai-context/` (git-tracked) | `.ai-context/` tracked markdown/JSON + gitignored `local/` for SQLite |
| Delivery form | Proxy is primary product | Proxy is Layer 4 of 5 | One system, phased: CLI → proxy → MCP/dashboard |
| Routing | Rules + `@local/@gemini/@claude` + pruning | Tier 0/1/2 | Tier 0/1/2 with override tags; pruning on Tier 2 dispatch |
| Failover | 429 + 85% threshold | 429 + "approaching limit" | Reactive 429 + proactive ≥85% of rolling hourly window |
| Handoff | Compressed brief injected on switch | 7-field `HANDOFF.md` + `SESSION_STATE.json` | Doc 2 schema; injection is a Phase 3 consumer |

## 2. Decisions

### D1 — State layout (locked)

```
<repo>/.ai-context/
├── ARCHITECTURE.md      # stack, conventions, non-negotiable constraints (human-owned)
├── DECISIONS.md         # append-only decision log (human-owned)
├── HANDOFF.md           # 7 mandatory sections; rendered from state
├── SESSION_STATE.json   # machine-readable mirror / source of truth for session facts
├── config.toml          # repo config: stack preset, budgets, optional profile override
└── local/               # GITIGNORED runtime state
    ├── telemetry.db     # SQLite (Phase 2+: compression_runs; Phase 3: requests/quota)
    ├── cache/
    └── logs/
```

Human edits always win; regeneration requires explicit confirmation. The seven
handoff sections: Project Identity & Stack, Architectural Guardrails, Current
Objective, Completed Steps, Active Working Set, Known Issues & Open Decisions,
Immediate Next Action.

### D2 — Storage & secrets (locked)

SQLite is telemetry/quota only, never project truth. Phase 2 repo table:
`compression_runs(id, ts, kind, model, prompt_tokens, completion_tokens, duration_ms, status)`.
Phase 3+ adds per-repo `request_log` and `runtime_state` (`active_provider`), plus
machine-global `~/.ai-wrap/telemetry.db` (`quota_events`, `cooldowns`) so rolling
rate-limit windows and cooldowns apply across repositories. `savings_daily` rollup
is deferred to Post-MVP.
Secrets live only in `~/.ai-wrap/credentials.env` (Phase 3), never in repos.
Machine-global config: `~/.ai-wrap/config.toml` (override dir via `AI_WRAP_HOME`).

### D3 — Tech stack (locked)

Python (`requires-python = ">=3.12"`) + uv + Typer + httpx + pydantic + rich
for core; FastAPI + uvicorn live in optional extra `ai-wrap[proxy]`; stdlib `sqlite3`;
pytest + ruff. Rationale: Ollama's OpenAI-compatible endpoint makes local models just
another backend; direct `httpx` adapters (open-source pass-through for Gemini/Ollama and
a focused Messages↔OpenAI translator for Anthropic) avoid third-party gateway dependency
churn on Python 3.14; FastAPI StreamingResponse + httpx streaming provides pre-first-byte
failover in one language for CLI, proxy, tests, and telemetry.

### D4 — Local model assignment (locked: dual-hardware, no hardcoded GPU)

| Role | `6gb` profile (6 GB VRAM) | `12gb` profile (12 GB+ VRAM) |
|---|---|---|
| Router / compression / handoff drafting | `llama3.2:latest` (3B) | `llama3.2:latest` |
| Tier 1 codegen | `qwen2.5-coder:1.5b` | `qwen2.5-coder:latest` (7.6B Q4_K_M) |
| Heavy codegen (opt-in `@local`) | `qwen2.5-coder:latest` (CPU-offloaded) | `qwen2.5-coder:latest` |
| Embeddings (post-MVP) | `nomic-embed-text` | `nomic-embed-text` |

`ollama.base_url` is configurable (`http://localhost:11434` default; LAN/VPN/Tailscale
IP for remote hosts). Profile resolution: `--profile` CLI flag > repo config > global
default (`6gb`). When `max_loaded_models <= 1`, `triage` probes Ollama `/api/ps` so it
never triggers a cold VRAM swap just to classify. Tier 0 is deterministic tooling only
(ruff / pytest / eslint / tsc / vitest / playwright), never an LLM.

### D5 — Subscription boundary (locked)

Phases 1, 2 and 4 use **only** local files + local Ollama: zero cloud calls,
zero API keys, fully compatible with Antigravity ⇄ VS Code ⇄ CLI handoffs on
plain subscriptions. **Phase 3 alone** introduces the API-key path (Gemini API +
Anthropic API adapters). Hard boundary: no Phase 1/2 module may import from
`proxy/` or `router/`.

### D6 — Failover semantics (Phase 3 contract, locked)

On HTTP 429/529/5xx/transport errors: mark global provider cooldown (honor
`retry-after` seconds or HTTP-date, else 5-minute default; 30s on transport error) and
replay against the priority-ordered provider chain (optionally falling back to `local`).
Proactive: when rolling 60-minute usage (`quota_events`, HTTP 200 only) >= 0.85 * cap,
pre-route subsequent Tier 2 requests to the next candidate. Failover replays attach the
latest compressed handoff pack (`runtime_state.active_provider` tracks switches without
dirtying repo-tracked `SESSION_STATE.json`). Proxy enforces loopback `Host` and
same-origin `/api/*` checks, and binds `127.0.0.1`/`localhost`/`::1` only.

### D7 — Roadmap (locked)

| Phase | Scope | Status |
|---|---|---|
| 0 | Scaffold (uv, Typer, pydantic, pytest, ruff) | Done |
| 1 | State & handoff protocol: `init`, `status`, `handoff update`, `validate` | Done |
| 2 | Ollama compressor CLI: `compress diff`, `compress log`, `handoff generate`; `compression_runs` telemetry | Done |
| 3 | OpenAI-compatible proxy, Tier 0/1/2 router, `@tag` overrides, 429/85% failover (API keys) | Done |
| 4 | MCP server + minimal status dashboard | Done |
| 5A | Storage/SQLite/proxy security, Windows stdio/hooks, 6 GB VRAM `/api/ps` triage, MCP pull-forward | Done |
| 5B | OSS packaging (`ai-wrap[proxy]` split, `LICENSE`, CI/CD, config/README docs, dogfooded `.ai-context`) | Done |

### D8 — Dual-stack presets (locked)

`ai-wrap init` auto-detects `python` (pyproject/setup.py/requirements.txt),
`ts-next` (package.json) or `mixed`; overridable via `--stack`. Tier 0 presets:
Python → `ruff check`, `ruff format`, `pytest`; TS/Next.js → `eslint`,
`tsc --noEmit`, `vitest run`, `playwright test`.

### D9 — Protocol fixed point (locked, discovered during implementation)

Commits touching **only** `.ai-context/` are excluded from staleness detection
and from Completed-Steps appends (`git log sha..HEAD -- . ":(exclude).ai-context/"`).
Otherwise committing the handoff artifacts would itself make the handoff stale,
and the protocol could never reach a clean fixed point. Corollary of diff-based
pathspec filtering: empty (`--allow-empty`) commits carry no diff and are
therefore not counted as new work either.

## 3. Phase 1 verification criteria (met)

- `uv run ai-wrap --help` renders all commands; `uv run ruff check .` clean.
- `ai-wrap init` in a scratch repo produces schema-valid artifacts; `.gitignore`
  gains `.ai-context/local/`; re-init preserves human-owned files.
- `handoff update` auto-fills ≥5/7 handoff fields from git (identity, guardrails
  pointer, completed steps via commits, working set via working-tree changes,
  metadata), prompting only for objective/next action.
- `status` flags staleness after a real commit and reports fresh after update;
  state-only commits never trigger staleness (D9).
- Full test suite passes **offline** (no Ollama, no network, no credentials).

## 4. Phase 2 decisions (implemented)

- **Streaming client (G3):** `read_timeout` = max silence *between* NDJSON chunks
  (60 s), never total wall time — a 41.6 s cold model load on the GTX 1060 proved
  non-streaming timeouts would abort legitimate runs. Streaming also yields true
  TTFT (time to first chunk) plus final-chunk token/duration stats.
- **Structured output (G2):** Ollama native `format` = Pydantic `model_json_schema()`
  (probe-verified on `llama3.2:3b`), field caps + `enforce_budget` backstop for the
  1,200-token output budget, one corrective retry then clean `StructuredOutputError`.
- **Noise filtering (G1):** `.ai-context/`, lockfiles (`uv.lock`, `package-lock.json`,
  `pnpm-lock.yaml`, `yarn.lock`), binary chunks, `.min.js/.min.css` excluded before
  the model sees anything; deterministic per-file truncation (sorted by path,
  line-level cuts, omission notes, `max_files=40`, hard budget guarantee).
  Token estimate = `ceil(chars/4)` (documented heuristic, no tokenizer dep).
- **Telemetry (G4):** `.ai-context/local/telemetry.db` → `compression_runs`
  (kind, model, status, prompt/eval tokens, est. input tokens, ttft/total ms,
  error). Success *and* failure rows; `status` shows the ROI line for ok runs.
- **`handoff generate`:** writes the brief to the auto-owned `ai_brief` state field
  rendered as `## AI Diff Brief (auto)` — human-owned fields are never modified
  (supersedes the earlier "fill empty human fields" idea; strictly safer).
- **`hook install`:** opt-in, marker-checked, non-blocking post-commit reminder.
- All client tests run offline via `httpx.MockTransport`.

## 5. Phase 3 decisions (implemented)

- **Direct httpx adapters, no litellm (guardrail 1):** Ollama + Gemini already speak
  OpenAI JSON/SSE (thin pass-through); only Anthropic needs a focused Messages API
  translator (request/response + SSE + tool_calls). Confirmed motivation: litellm's
  Python 3.14 churn (uvloop startup failure #20933; repeated PyO3/fastuuid/packaging
  fix PRs #18408 #17931 #17739 #16860 #16763; open feature request #16956).
- **Pre-first-byte failover (guardrail 2):** adapters return only after the upstream
  status is known; the engine retries 429/529/5xx/network errors against the next
  candidate (cooldown = `Retry-After` else 300 s; 30 s for network errors), and skips
  providers whose rolling 60-min usage ≥ 85% of configured caps (`provider_windows`,
  `cooldowns`). Streaming usage is recovered by a tee that parses the final SSE chunk.
  Non-retryable 4xx pass through unchanged; malformed client JSON → clean 400.
- **Routing (guardrail 3):** `@local/@gemini/@claude/@cloud` tags stripped pre-forward;
  model-name aliases pin providers; presets `max_quality` / `balanced` / `quota_saver`;
  keyword heuristics first, llama3.2 triage only when ambiguous, cloud on triage failure.
  Forced overrides pin a single provider (no quota filtering, no failover).
- **Handoff injection (guardrail 3):** on provider switch, `<ai-wrap-handoff>` block
  (≤ ~800 tokens, prefers `ai_brief`) prepended to the system prompt; content-based
  dedup means consecutive turns never accumulate copies; switch recorded in
  `SESSION_STATE.json.active_provider` (in-memory fallback outside repos).
- **Security (guardrail 4):** loopback-only bind enforced in `serve`; keys resolved
  from env or `~/.ai-wrap/credentials.env` only; `request_log` holds routing/token
  metadata — never payloads or keys (asserted by test).
- **M3.0 (stat prepend):** `git diff --stat` gives the 3B compressor the complete file
  list even when patches are truncated — live A/B: 20 files named vs. 1 before.
- **Transport quirks found by live testing:** httpx.MockTransport returns responses
  with `is_stream_consumed=True` on receipt (eager body) — adapters handle both
  eager and true-streaming paths. PowerShell 5.1 mangles inline curl JSON; smoke
  tests use `--data-binary @file`.

## 6. Phase 4 decisions (implemented)

- **Hand-rolled MCP stdio server (guardrail 1):** `uv pip install --dry-run mcp`
  resolved cleanly on Python 3.14 (mcp 2.3.0, all wheels) but pulls 17 extra
  packages (cryptography/cffi/pywin32/pyjwt/jsonschema stack) for HTTP-transport
  and OAuth features we do not use. A ~200-line JSON-RPC 2.0 stdio server has
  zero new dependencies and total stdout control. `aiorch/mcp/` stays a narrow
  boundary so an SDK swap remains a localized change if ever needed.
- **Stdout hygiene by construction:** stdout = one JSON-RPC frame per line,
  nothing else; readiness/logs go to stderr. Test asserts every emitted line
  parses as JSON-RPC (plus live stdio handshake verification).
- **MCP surface:** 7 tools (`get_handoff`, `get_architecture`, `get_decisions`,
  `update_handoff`, `record_decision`, `compress_diff`, `get_status`) + 4
  `ai-context://` resources; `mcp config` prints IDE snippets with real paths.
  `update_handoff` writes only explicitly provided fields (agent-invoked, same
  semantics as `handoff update`).
- **Zero-build dashboard:** single inline HTML/vanilla-JS page at `/dashboard`
  backed by `/api/status`, `POST /api/preset`, `POST /api/cooldowns/{provider}/clear`.
  `/api/status` uses the app's effective runtime config (kept in sync by the
  preset endpoint); preset persists to `~/.ai-wrap/config.toml` via a
  comment-preserving text patch.
- **Shared aggregation:** `aiorch/status.py` feeds MCP `get_status` and
  `/api/status` from one implementation. ROI: offload ratio = local/(local+cloud)
  tokens from `request_log`; compression tokens summed separately;
  `est_cost_saved_usd` = (local + compression) tokens × `[dashboard]
  cost_per_mtok` (default $3/M — heuristic, configurable).

## 7. Post-MVP candidates

Semantic caching, `savings_daily` aggregation, VS Code status-bar extension
(the `/api/*` endpoints are already reusable), team/cloud sync (out of scope).

