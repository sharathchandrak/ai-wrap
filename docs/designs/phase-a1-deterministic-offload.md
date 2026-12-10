# Phase A1: Deterministic-First Reversible Offload, Fidelity Guard, and Local Persistence

*   **Author:** Sharath Chandra Rushi Kudikala
*   **Status:** Implemented
*   **Date:** 2026-12-10

--------------------------------------------------------------------------------

## Overview

`ai-wrap` (packaged in Python as `aiorch`) helps developers working across subscription IDEs (Antigravity, VS Code with Cline, Claude Code, Cursor) move portable project handoff state (`.ai-context/HANDOFF.md` and `.ai-context/SESSION_STATE.json`) between tools without pasting verbose git diffs or failing test logs into cloud model context windows. Machine-local artifacts (telemetry databases, logs, and temporary files) live under `.ai-context/local/` (added to the repository's `.gitignore` during `ai-wrap init`), while IDE agents invoke `ai-wrap` through CLI commands, Model Context Protocol (MCP) tools, and IDE lifecycle hooks. Alongside this subscription-mode core, `ai-wrap` ships an optional local HTTP proxy/router mode that remains strictly separated by the `D5` boundary (core modules under `state/`, `compress/`, `cache/`, `telemetry/`, `system/`, `hooks.py`, and `mcp/` never import `proxy/` or `router/` and never require cloud API keys).

Today, `ai-wrap`'s diff and log compression fails when no Ollama server is running, accepts small local model summaries without checking factual accuracy, leaves log output unscrubbed, and counts local model compute rather than actual context tokens kept out of cloud prompts.

This document specifies **Phase A1**, the first of three independently releasable increments under the Spine A umbrella RFC ([verifiable-local-offload.md](verifiable-local-offload.md)):

1.  **Deterministic-first, reversible local filtering:** Diff and log compression always produce a secret-scrubbed, evidence-preserving **deterministic skeleton** first. Diffs emit a post-exclusion file summary plus risk-ranked paths and hunk headers; logs emit ANSI-stripped, deduplicated error and traceback clusters with exact line ranges. CPU-only machines without Ollama succeed by default. When Ollama is reachable, deterministic mode is not forced, and the input meets `min_llm_tokens` (250 tokens), the model adds an optional structured narrative overlay inside a single shared output token budget (`cfg.budget_tokens`, default 1,200). Deterministic fidelity checks validate the overlay before budget trimming and fall back immediately to the deterministic skeleton on any mismatch.
2.  **Rollback-safe local persistence and accurate token accounting:** Machine-local SQLite telemetry (`.ai-context/local/telemetry.db`, distinct from machine-global `~/.ai-wrap/telemetry.db`) upgrades idempotently across concurrent processes using additive-only schema changes, recording execution mode, fidelity outcome, and clamped net context tokens kept out of cloud context per compression run, and cleaning up expired daily rollups and capture files via `ai-wrap history prune`.
3.  **Lifecycle hook observability and path safety:** IDE lifecycle hooks fix SQLite read-only URI escaping for repository paths containing `#` or `%` and write a JSON receipt file (`.ai-context/local/last_hook.json`) using only the Python standard library on fast paths, storing non-clobbering `session_start` and `stop` slots (including `shims_refreshed`) so users and Phase A2 UIs can verify startup context injection and turn-end shim refreshes.

Phase A1 delivers standalone CLI and MCP improvements while establishing the storage and hook-receipt foundation needed by **Phase A2** (plain-English telemetry UI overhaul across Antigravity and VS Code, model-partitioned semantic cache, interactive model pickers, and UI safety guards) and **Phase A3** (optional `llama-server` / OpenAI-compatible local HTTP backend), each of which has its own design document.

--------------------------------------------------------------------------------

## The Problem

External developers using `ai-wrap` v0.8.5 encounter five reliability and trust gaps in local compression, local checks, and startup hooks:

1.  **Compression fails when Ollama is absent or stopped:** Both `ai-wrap compress diff` / `compress_diff` and `ai-wrap compress log <source>` / `compress_log` unconditionally require an active Ollama model. Developers on CPU-only laptops or machines without Ollama receive a hard error instead of deterministic noise filtering and error extraction.
2.  **Unverified small-model summaries can silently degrade cloud prompts:** Small local models (1.5B–3B parameters) can cite file paths that do not exist in a diff, contradict a failing check exit code by reporting informational severity, or expand short inputs into larger outputs. In addition, the output token-budget trimmer can silently remove list items (changed files, risks, and even the final root-cause entry) to fit the output token cap without warning the caller that evidence was dropped. Because raw logs are discarded rather than saved behind a bounded file pointer, cloud agents cannot read a specific line slice when more detail is needed.
3.  **Unscrubbed log output and unwanted `.ai-context/local/` writes in uninitialized repositories:** Neither log compression nor allowlisted local checks (`Tier 0` checks via `ai-wrap check` / `run_tier0` — local lint, format, typecheck, and test commands run with zero cloud tokens) execute secret redaction on captured output, risking leaked API keys, bearer tokens, or credential URIs. Running local checks or compression in a repository that has not run `ai-wrap init` (no `.ai-context/` directory and no `.ai-context/local/` `.gitignore` entry) currently creates `.ai-context/local/telemetry.db` inside the repository. Uninitialized local checks also fall back to a mixed-stack preset instead of auto-detecting the repository's stack.
4.  **Local telemetry cannot distinguish net savings from local compute, lacks a schema migrator, and leaves stale files behind:** Compression telemetry currently stores only Ollama compute tokens (`prompt_tokens + eval_tokens`) rather than net context tokens removed (`raw` minus `emitted`), so deterministic runs display `0 tok` in CLI and history views and `ai-wrap status` prints `0 tokens kept local`. Local SQLite storage also lacks an idempotent cross-process schema migration path, and `ai-wrap history prune` deletes old request, compression, and handoff checkpoint rows while leaving daily rollups and local capture artifacts unpruned.
5.  **Startup hooks leave no execution receipt and break on special path characters:** When an IDE runs the `session-start` hook to inject handoff context automatically, no local receipt proves whether injection happened, how large it was, or whether it hit the 3,200-character brief cap. On Windows and POSIX paths containing `#` or `%`, opening the read-only local telemetry database to fetch the latest local check result also fails due to unescaped URI construction.

Phase A1 resolves these core compression, scrubbing, migration, storage, pruning, and startup-hook reliability gaps inside `ai-wrap`'s pure-Python core, while leaving legacy `status_report()["roi"]` JSON keys and `savings_daily` schemas unchanged until Phase A2 replaces UI displays.

--------------------------------------------------------------------------------

## Goals

*   **Zero-Ollama deterministic compression and failure condensing:** `ai-wrap compress diff`, `ai-wrap compress log <source>`, and MCP tools `compress_diff` / `compress_log` succeed when Ollama is unavailable or when deterministic mode is forced (`--deterministic` on CLI, `deterministic=True` on MCP). Diff compression emits a scrubbed deterministic skeleton (post-exclusion changed-file summary plus risk-ranked paths and hunk headers prioritized by the active working set — the files currently tracked under edit in `SESSION_STATE.json` — followed by source, config, tests, and docs, while excluding lockfiles, binaries, minified assets, and secret files). Log compression and failing local checks (`ai-wrap check` / `run_tier0`) emit ANSI-stripped, deduplicated error/traceback/assertion clusters with exact line ranges instead of unstructured head/tail truncation.
*   **Deterministic fidelity gate with shared budget and immediate fallback:** When Ollama is reachable, deterministic mode is not forced, and input meets the small-input threshold (`min_llm_tokens`, default `250`), the model generates an optional structured narrative overlay within a single shared `cfg.budget_tokens` envelope (~55% skeleton / ~45% overlay in hybrid mode; 100% skeleton on deterministic or fallback runs). Deterministic fidelity checks run before budget trimming: Windows-normalized path grounding against all post-exclusion diff paths (including rename sources), error-signature retention for logs containing failure anchors, non-zero exit-code polarity (rejecting informational, `"unknown"`, `"low"`, or empty severities and empty root causes), and overlay net token reduction (`pre_trim_overlay_tokens < raw_est_tokens`). Any failure discards the overlay immediately with a warning naming the failed rule. Post-fidelity budget trimming records explicit omission notices whenever items are dropped and retains the final evidence entry.
*   **Consistent secret redaction and uninitialized-repo isolation:** All log compression outputs, `run_tier0` outputs, diff patches, and capture files strip ANSI sequences *before* running secret redaction (`scrub_secrets()`). Secret and binary files excluded from diffs are never written to capture files, and secret-category exclusion notes withhold filenames. Running local checks or compression in an uninitialized repository (no `.ai-context/`) auto-detects the stack for checks, keeps the same compression behavior, and creates zero files or directories under `.ai-context/`.
*   **Bounded, Windows-safe, line-synchronized capture storage and complete pruning:** In initialized repositories, scrubbed raw captures are stored under `.ai-context/local/logs/captures/` with Windows-safe filenames (no colons), POSIX `0600` permissions, and hard file-count/size caps (`500 KB/file`, `50` files, `10 MB` total). Oversized (`> 500 KB`) logs trim the middle on UTF-8 newline boundaries and synchronize skeleton line labels (`[capture lines C1-C2]` for retained head/tail clusters and `[orig lines L1-L2; omitted from 500KB capture]` for middle-only clusters). `ai-wrap history prune` removes expired capture files (even without `telemetry.db`) and expired `savings_daily` rows without touching `.ai-context/local/logs/hooks.log`.
*   **Rollback-safe local SQLite migration and net-token recording:** Local SQLite telemetry upgrades idempotently under a cross-process lock using additive-only columns so existing v0.8.5 installations continue reading and writing safely. Per-run compression records store execution mode, fidelity outcome, and clamped net context tokens removed (`max(0, raw_est_tokens - emitted_est_tokens)`), updating CLI `roi_summary()`, `_print_metrics()`, and `ai-wrap history` while leaving `status_report()["roi"]` JSON keys untouched until Phase A2.
*   **Pure-stdlib hook receipts and path-safe URI reads:** The `session-start` and non-drifted `stop` hook fast paths stay pure Python standard library (zero third-party imports, zero SQLite writes), resolve and URI-encode the read-only telemetry DB path for `#` and `%` directories, and update `.ai-context/local/last_hook.json` atomically under a bounded-retry pure-stdlib lock (`<= 15 ms` lock wait cap, fail-open) using non-clobbering `session_start` and `stop` slots.
*   **Preserve core architectural boundaries:** Stay within the 4 core runtime dependencies (`typer`, `httpx`, `pydantic`, `rich`), preserve `D5` isolation from `proxy/` and `router/`, keep local checks deterministic by default (`compress_on_fail=False`), and make zero breaking changes to the `status_report()["roi"]` JSON contract.

--------------------------------------------------------------------------------

## Non-Goals

*   **Phase A2 user-interface, cache, and model-picker work (separate Phase A2 design doc):** Adding plain-English `offload` telemetry to `status_report()` JSON, rewriting status/savings cards in the Antigravity MCP App, VS Code Webview, and optional proxy web dashboard, adding an in-DOM preview/confirmation drawer before posting handoffs to chat, separating IDE switching from rate-limit cooldown toggles, partitioning the semantic Q&A cache by embedding model/dimension, file-locking global configuration writes, and building CLI/UI model pickers.
*   **Phase A3 local runtime abstraction (separate Phase A3 design doc):** Extracting a multi-backend HTTP runtime protocol or adding optional `llama-server` / OpenAI-compatible local server support alongside Ollama.
*   **Distribution and onboarding updates (deferred to a separate distribution brief):** VS Code Marketplace / Open VSX publishing, automated `.vsix` GitHub Release uploads, generating an `AGENTS.md` IDE rule file, and rewriting `README.md`.
*   **Permanent anti-goals:** Native C++/Rust dependencies (`llama-cpp-python`, `tree-sitter`, `numpy`, `sqlite-vec`), subprocess integration with external CLI trackers or token filters such as `ccusage` or `rtk`, LLM-as-a-judge validation calls (local or cloud), or scraping undocumented private IDE databases and chat transcripts.

--------------------------------------------------------------------------------

## Open Questions

_None remaining. All Phase A1 architectural questions and design trade-offs (diff raw-token baseline, capture write policy, skeleton/overlay composition, shared `budget_tokens` with overlay-only `no_net_reduction` check, and dual-coordinate remapping on oversized `> 500 KB` captures) are resolved and locked in the Technical Plan below._

--------------------------------------------------------------------------------

## Critical User Journeys (CUJs)

### CUJ 1: CPU-Only or Offline Developer Compresses a Diff or Failing Log

*   **Given**: A developer works in an initialized `ai-wrap` repository on a machine where Ollama is not installed or stopped, and has either a multi-file git diff (including lockfiles and `.env` changes) or a 600-line failing `pytest` log containing a bearer token.
*   **When**: The developer runs `ai-wrap compress diff` or `ai-wrap compress log test.log` (or an IDE agent invokes MCP `compress_diff` / `compress_log`) with default flags or `--deterministic` / `deterministic=True`.
*   **Then**: The command exits `0` without Ollama errors, drops lockfiles and secret files (withholding excluded secret filenames from notes), redacts the bearer token, saves the scrubbed post-exclusion diff or raw log under `.ai-context/local/logs/captures/`, and returns a deterministic skeleton listing exact changed paths and hunk headers (for diffs) or deduplicated error clusters with exact line ranges (for logs). Local telemetry records the run as `deterministic` with clamped net tokens saved; `ai-wrap status` reports net tokens kept local instead of `0 tokens kept local`, and `ai-wrap history` displays emitted tokens (plus `raw->emit` and `saved` counts) instead of `0 tok`.

### CUJ 2: Local-LLM User Receives a Fidelity-Verified Overlay or Immediate Fallback

*   **Given**: A developer has Ollama running locally with a small model (1.5B–3B) and compresses a diff or failing log of at least 250 tokens (`min_llm_tokens`) without `--deterministic`.
*   **When**: The local model produces a structured summary, and either (a) all deterministic fidelity checks pass or (b) the model cites a file path absent from the diff, omits primary error signatures from a failing log, labels a known non-zero Tier 0 check failure (`exit_code != 0`, supplied by `ai-wrap check --compress-on-fail` / `run_tier0`) as informational or `"unknown"`, or produces an untrimmed overlay at least as large as `raw_est_tokens`.
*   **Then**:
    *   In case (a), the user receives the deterministic skeleton and verified narrative overlay inside the shared `cfg.budget_tokens` envelope; if budget trimming drops optional items, an explicit omission notice is shown while retaining the final evidence entry.
    *   In case (b), the overlay is discarded immediately without an LLM retry loop, the user receives the full-budget deterministic skeleton plus a warning naming the failed check, and local telemetry records `deterministic_fallback` with `fidelity_status="failed"`.
    *   If the input is below `min_llm_tokens` (250), Ollama is skipped without counting a fidelity failure.

### CUJ 3: Developer Runs Local Checks Safely in Initialized and Uninitialized Repos

*   **Given**: A failing test command prints an ANSI-colored API key (`API_KEY=...`) and a 400-line traceback.
*   **When**: A developer or IDE agent runs `ai-wrap check tests` / `run_tier0(check="tests")` with default settings (`compress_on_fail=False`) in (a) an initialized repository with `.ai-context/` and (b) an uninitialized repository without `.ai-context/`.
*   **Then**:
    *   In both repositories, the stack is auto-detected rather than defaulting to `"mixed"`, ANSI codes are stripped before secret redaction, the API key is redacted, and failing output is condensed via the deterministic error-cluster extractor without calling Ollama. If `compress_on_fail=True` / `--compress-on-fail` is explicitly requested, `res.output` retains the deterministic skeleton while `res.compressed_digest` adds only the incremental verified LLM overlay (empty when deterministic/offline, with notes in `res.notes`), creating at most one capture file.
    *   In case (a), local telemetry records the check run and saves one bounded scrubbed capture file for the failure (or for passing checks exceeding 1,500 tokens, skipping short passing runs).
    *   In case (b), zero files or directories are created under `.ai-context/`.

### CUJ 4: Existing v0.8.5 Repository Upgrades Safely and Prunes Old History and Captures

*   **Given**: A repository already contains a v0.8.5 local telemetry database with prior compression and daily rows, accumulated files in `.ai-context/local/logs/captures/`, and diagnostic entries in `.ai-context/local/logs/hooks.log`.
*   **When**: Concurrent CLI and MCP processes open the repository under Phase A1, and the developer later runs `ai-wrap history prune --older-than 30d` (or `--older-than all`).
*   **Then**: The cross-process locked migration upgrades the database once without errors, data loss, or v0.8.5 incompatibility. Pruning deletes expired request logs, compression runs, handoff checkpoints, `savings_daily` rows, and old capture files (even if `telemetry.db` is missing) while leaving `hooks.log` untouched.

### CUJ 5: IDE Lifecycle Hooks Work on Special-Character Paths and Record Non-Clobbering Receipts

*   **Given**: An initialized repository sits at a path containing `#` or `%` (such as `C:/work/proj#1/app`), and Antigravity or Claude Code runs `ai-wrap hook-event session-start` at startup followed by `ai-wrap hook-event stop` after agent turns (even when no managed IDE rule shims exist).
*   **When**: The startup and turn-end hooks execute.
*   **Then**: The startup hook reads the latest local check verification from telemetry without URI path errors, emits the wrapped handoff payload in pure stdlib with exit code `0`, and atomically records the `session_start` slot in `.ai-context/local/last_hook.json`. Subsequent `stop` hook executions update only the `stop` slot (recording `shims_refreshed: true` only when managed gitignored IDE rule shims were refreshed due to git drift, else `false`) without overwriting `session_start`, and any lock contention or write error fails open so IDE startup is never blocked.

--------------------------------------------------------------------------------

## Technical Plan (Architecture)

### Locked Architectural Decisions

1.  **Diff raw-token baseline:** `raw_est_tokens` for `compress diff` measures **post-noise, pre-truncation, scrubbed code-diff tokens only** — the sum of estimated tokens across kept patches after excluding lockfiles, `.ai-context/`, binaries, minified assets, and secret files, and before `max_files` capping, per-file truncation, or LLM summarization.
2.  **Capture-file write policy:** In initialized repositories (`.ai-context/` exists), scrubbed captures under `.ai-context/local/logs/captures/` are written for **all `compress log` runs, all failing or truncated (`> 1,500` tokens) `run_tier0` / `ai-wrap check` runs, and all `compress diff` runs** (except handoff distillation calls `handoff generate` and `resume --distill`, which discard capture pointers and pass `write_capture_file=False`). Passing, non-truncated local checks skip capture writes. Uninitialized repositories never create `.ai-context/` directories or write captures/telemetry.
3.  **Skeleton + overlay composition:** `CompressionOutcome` keeps `skeleton: str` (always populated) separate from `summary: DiffSummary | LogSummary | None` (populated only when an optional local LLM overlay passes fidelity) and `compact_brief: str`. `compress diff` / `compress log` (CLI and MCP) emit the full skeleton + optional verified overlay; `ai-wrap handoff generate` and `ai-wrap resume --distill` render a compact handoff brief (the verified overlay when present, or the compact deterministic diff brief capped at 2,400 characters—safely inside `hooks.py`'s 3,200-character startup limit).
4.  **Shared `budget_tokens` envelope & overlay-only `no_net_reduction` gate:** Keep `min_llm_tokens = 250`. In hybrid mode (validated overlay attached), `skeleton` and `overlay` share one `cfg.budget_tokens` (1,200) envelope (~55% skeleton / ~45% overlay); on deterministic or fallback runs (`summary is None`), the skeleton receives 100% of `cfg.budget_tokens`. `no_net_reduction` is evaluated before budget trimming against the **untrimmed LLM overlay alone** (`pre_trim_overlay_tokens >= raw_est_tokens`), accepting that `skeleton + overlay` can exceed `raw_est_tokens` (bounded by `cfg.budget_tokens`) on 250–500 token error-dense inputs while clamping telemetry `net_tokens_saved = max(0, raw_est_tokens - emitted_est_tokens)`.
5.  **Dual-coordinate capture line synchronization on >500 KB logs:** When a scrubbed log exceeds `max_capture_bytes` (500 KB), `write_capture()` trims the middle on UTF-8 newline boundaries (head 20% + banner + tail 80%) and returns line-mapping metadata. The log skeleton extractor scans the full untrimmed log for error clusters, remaps head/tail clusters to `[capture lines C1-C2]` matching the saved capture file 1:1, and labels clusters strictly inside the omitted middle as `[orig lines L1-L2; omitted from 500KB capture]`.
6.  **Pure-stdlib dual-slot hook receipts:** Fix `hooks.py` URI reads via `Path.resolve().as_uri() + "?mode=ro"` and atomically update `.ai-context/local/last_hook.json` using pure-stdlib code under a bounded-retry non-blocking lock (`<= 15 ms` total wait, fail-open, zero SQLite writes) with non-clobbering `session_start` and `stop` slots.
7.  **Additive SQLite v3 migration & telemetry boundary:** Lock-guarded (`file_lock`) idempotent schema migration bumping `LOCAL_SCHEMA_VERSION = 3` with 6 additive `NOT NULL DEFAULT` columns on `compression_runs` only (backward-compatible with v0.8.5 reads/writes; `status_report()["roi"]` JSON keys and `savings_daily` schema remain unchanged until Phase A2).

### End-to-End Data Flow

```text
  [git diff] / [raw log] / [run_tier0 stdout+stderr]
                         |
                         v
       1. Noise & Secret Hygiene (filtering.py)
          - Diffs: split_diff() -> drop noise_reason() & binaries
                   -> anonymize secret exclusion notes
                   -> scrub_secrets() on kept patches -> raw_est_tokens
          - Logs / Tier 0: strip_ansi() -> scrub_secrets()
                   -> raw_est_tokens
                         |
                         v
       2. Bounded Capture Store (captures.py) [initialized repos only]
          - Skip for passing <= 1,500-tok checks & handoff/resume distill
          - UTF-8 newline-aligned head(20%)+tail(80%) trim if > 500 KB;
            return line-mapping metadata
          - Write YYYYMMDDTHHMMSSZ-<kind>-<6hex>.log (POSIX 0600);
            evict oldest excluding new file (count <= 50, total <= 10 MB)
                         |
                         v
       3. Deterministic Skeleton Builder (skeleton.py)
          - Diffs: post-exclusion +add/-del summary, priority-ranked
                   hunk headers, capture pointer
          - Logs / failed Tier 0: full-stream error clusters + exact
                   line ranges (remapped to [capture lines C1-C2] or
                   [orig lines L1-L2; omitted from 500KB capture])
                         |
          +--------------+-----------------------------+
          | deterministic=True OR                      | deterministic=False AND
          | raw_est_tokens < min_llm_tokens (250) OR   | Ollama reachable AND
          | Ollama unreachable / OllamaError           | raw_est_tokens >= 250
          |                                            v
          |                              4. Optional Local-LLM Overlay
          |                                 - Grounded prompt (Exit code +
          |                                   error clusters / full file list)
          |                                 - chat_structured() -> DiffSummary / LogSummary
          |                                            |
          |                                            v
          |                              5. Deterministic Fidelity Gate (fidelity.py)
          |                                 [BEFORE enforce_budget_with_notes()]
          |                                 - Diff: Windows-normalized path grounding
          |                                   against full post-exclusion kept_files
          |                                   + rename sources
          |                                 - Log: error-signature retention +
          |                                   exit-code polarity (rejects info/ok/
          |                                   pass/none/success/unknown/low/"")
          |                                 - Both: overlay net-reduction check
          |                                   (pre_trim_overlay_tokens < raw_est_tokens)
          |                                            |
          |                                    fail ---+--- pass
          |                                     |             |
          |                                     |             v
          |                                     |   6. Non-Empty Budget Trim with
          |                                     |      Omission Notices (schemas.py)
          |                                     |      - Hybrid shared budget (~55% skel /
          |                                     |        ~45% overlay of cfg.budget_tokens)
          |                                     |      - Drops optional items with notes;
          |                                     |        keeps final/signature-bearing item
          |                                     |             |
          |                                     v             |
          |                     Fallback: summary = None,     |
          |                     mode = 'deterministic_fallback',
          |                     fidelity_status = 'failed',   |
          |                     rebuild 100%-budget skeleton, |
          |                     attach failed rule warning    |
          |                                     |             |
          +-------------------------------------+-------------+
                         |
          +--------------+------------------------------+
          v                                             v
   7a. Local Telemetry (telemetry/db.py)       7b. Output Rendering (service.py)
       [initialized repos only]                    [all repos]
       - record_run(): mode, fidelity_status,      - CLI/MCP compress ->
         raw_est_tokens, emitted_est_tokens,         render_compression_output()
         net_tokens_saved = max(0, raw - emit),    - handoff generate / resume
         bounded rule-code fidelity_warning          --distill -> render_handoff_brief()
                                                     (<= 2,400 chars)
```

### Component Architecture

#### 1. Noise Hygiene & Capture Store (`compress/filtering.py`, `compress/captures.py`)
*   **Pure-stdlib hygiene boundary (`filtering.py`):** Because `hooks.py` imports `scrub_secrets()` on its startup fast path, `filtering.py` stays pure Python standard library (zero `pydantic` or third-party imports). `filtering.py` owns `strip_ansi()`, log line-ending normalization, secret scrubbing, path normalization (safe for dotfiles such as `.github/`), and diff noise filtering. On git renames or copies, `noise_reason()` checks both source (`a/` / `rename from` / `copy from`) and destination (`b/`) paths so renaming a secret file to a benign name cannot bypass exclusion. Secret-category exclusions (`"secret/env file"`, `"private key/cert"`, `"secret/credentials file"`) emit anonymized notes without file paths so excluded secret names never leak into skeletons, LLM prompts, or captures.
*   **Pre-truncation diff baseline:** `FilteredDiff` retains `kept_paths` (patch-budgeted paths) for existing callers and adds `kept_files` (all scrubbed post-exclusion patches) plus `raw_est_tokens` (sum of tokens across scrubbed `kept_files` before `max_files` or budget truncation).
*   **Bounded capture store (`captures.py`):** Writes scrubbed captures under `.ai-context/local/logs/captures/` only in initialized repositories (`context_dir(root).is_dir()`), using Windows-safe UTC filenames without colons, POSIX `0600` file mode, and fail-open handling on disk `OSError`. Oversized (`> 500 KB`) inputs are trimmed on UTF-8 newline boundaries via `bound_capture_text()`, returning line-mapping metadata for skeleton synchronization. Capture count (`50`) and total size (`10 MB`) caps are enforced after each write while protecting the newly written file from self-eviction.

#### 2. Deterministic Skeletons & Fidelity Gate (`compress/skeleton.py`, `compress/fidelity.py`)
*   **Diff skeletons (`skeleton.py`):** Computes `+added/-deleted` line stats directly from post-exclusion `kept_files` patches (never invoking `git diff --stat` on excluded secret files), emits files in priority-tier order (`active_working_set` from `SESSION_STATE.json` -> source -> config -> tests -> docs) with hunk headers up to the active skeleton budget, and appends filtering notes plus the capture pointer. Output uses `cp1252`-safe ASCII punctuation (`->`, `-`).
*   **Log skeletons (`skeleton.py`):** Scans ANSI-stripped numbered lines against anchored failure regexes covering Python tracebacks, `pytest`, Rust `rustc`, TypeScript, `ruff`/`flake8`, `mypy`, `eslint`, `go test`, Node/npm, and timeouts. Expands `-2/+4` context windows, merges overlaps, deduplicates normalized repeated clusters, labels each cluster with capture-synchronized line ranges (supporting both unclipped `[lines L1-L2]` and oversized capture remapping), and falls back to `[lines 1-H]` / `[lines T-N]` head(20%)+tail(80%) slices when no anchors match.
*   **Deterministic fidelity gate (`fidelity.py`):** Runs before budget trimming on any optional LLM overlay:
    *   *Diff grounding:* Normalizes paths (`\` -> `/`, stripping leading `./` and single `a/`/`b/`, case-folding on Windows) against all post-exclusion `kept_files` paths plus `rename from` source paths.
    *   *Log signature & polarity:* Checks that at least one deterministically extracted error signature appears in `LogSummary.root_causes` when signatures exist, and rejects non-zero `exit_code` runs labeled with non-failure severities (`info`, `ok`, `pass`, `none`, `success`, `unknown`, `low`, `""`) or empty `root_causes`.
    *   *Overlay net reduction:* Rejects overlays whose untrimmed rendered token count meets or exceeds `raw_est_tokens`.
    *   Any failure triggers immediate fail-closed fallback to a 100%-budget deterministic skeleton with rule-code warnings.

#### 3. Shared Orchestration, Budget Trimming & Outcome Rendering (`compress/service.py`, `compress/schemas.py`, `compress/diff_compressor.py`, `compress/log_compressor.py`)
*   **Single composition layer (`service.py`):** `CompressionOutcome` stores `skeleton`, optional verified `summary`, `compact_brief`, execution `mode`, `fidelity_status`, `fidelity_warnings`, token accounting (`raw_est_tokens`, `emitted_est_tokens`, `net_tokens_saved`), and `capture_path`. Placing `render_compression_output()` and `render_handoff_brief()` in `service.py` (above `schemas.py` and `skeleton.py`) avoids circular imports, and a shared orchestration helper unifies bypass thresholds, offline `OllamaError` fallback, fidelity checking, shared `budget_tokens` splitting, and initialized-repo telemetry recording across diff and log compressors.
*   **Non-empty budget trimming (`schemas.py`):** `enforce_budget_with_notes()` trims optional lists (`risks`, `fix_options`) and trailing items first, promotes a signature-bearing root cause if needed before dropping trailing root causes, truncates text fields on the remaining item if still over budget while never popping the final `files[0]` or `root_causes[0]`, and returns explicit omission notices.

#### 4. Local Check Hygiene (`state/tier0.py`)
*   **Uninitialized stack detection & isolation:** Auto-detects repository stack when `.ai-context/config.toml` is absent instead of defaulting to `"mixed"`, and skips all `.ai-context/` telemetry and capture writes unless `context_dir(root).is_dir()`.
*   **Scrubbed non-duplicate output:** Strips ANSI sequences before scrubbing secrets on combined subprocess output, writes at most one capture file on failing or oversized (`> 1,500`-token) checks, renders failing output via `build_log_skeleton()`, and populates `compressed_digest` with only the incremental verified LLM overlay when `compress_on_fail=True` (leaving `compressed_digest` empty on deterministic/offline fallback so the skeleton is never emitted twice).

#### 5. Rollback-Safe Local SQLite v3 Migration, History & CLI/MCP Surface (`telemetry/db.py`, `telemetry/history.py`, `cli.py`, `cli_monitors.py`, `mcp/tools.py`)
*   **Additive v3 schema (`db.py`):** Bumps `LOCAL_SCHEMA_VERSION = 3` and adds 6 `NOT NULL DEFAULT` columns on `compression_runs` (`mode`, `fidelity_status`, `raw_est_tokens`, `emitted_est_tokens`, `net_tokens_saved`, bounded rule-code `fidelity_warning`). Migration runs under a cross-process file lock with unconditional `PRAGMA user_version` inspection and explicit SQLite transaction control (`BEGIN IMMEDIATE` ... `COMMIT`), remaining backward-compatible with v0.8.5 explicit-column reads and inserts.
*   **Accurate CLI & history reporting (`db.py`, `history.py`, `cli.py`, `cli_monitors.py`):** Updates CLI-only `roi_summary()` to prefer `net_tokens_saved` on v3 rows (leaving `status_report()["roi"]` JSON unchanged until Phase A2), updates `_print_metrics()` and `history.py` (`<= 60`-char summary + emitted token column) to surface deterministic savings, and extends `prune_history()` to prune `savings_daily` rows and capture files independently of `telemetry.db` while preserving `hooks.log`.
*   **CLI & MCP controls (`cli.py`, `cli_monitors.py`, `mcp/tools.py`):** Adds `--deterministic` (`CLI`) and `deterministic` (`MCP`) parameters to diff/log compression and `handoff generate`, fixes Rich markup crashes on bracketed skeleton tokens (`markup=False` / `rich_escape`), forwards fallback/fidelity warnings in `resume --distill`, and adds optional `capture_path` to MCP `run_tier0` responses.

#### 6. Pure-Stdlib Hook Receipts & Path-Safe URI Reads (`hooks.py`)
*   **Path-safe read-only DB access:** Uses `db_file.resolve().as_uri() + "?mode=ro"` and handles `sqlite3.Error`, `OSError`, and `ValueError` fail-open so paths with `#` or `%` never abort startup context injection.
*   **Non-clobbering dual-slot receipt (`.ai-context/local/last_hook.json`):** Written only inside initialized repositories (`.ai-context/` exists) via pure-stdlib atomic temp-file replacement under a bounded-retry non-blocking lock (`<= 15 ms` lock wait cap, fail-open). Records resolved IDE format (`_detect_format`), `session_start` (`ts`, `format`, `injected_chars`, `truncated`), and `stop` (`ts`, `format`, `shims_refreshed`) in separate slots—including `stop` receipts when no managed gitignored IDE rule shims (`shims`) exist—while keeping `session-start` and non-drifted `stop` (where `git` HEAD and working tree match `SESSION_STATE.json`) 100% Python standard library.
    ```json
    {
      "schema_version": 1,
      "ts": "2026-12-10T12:46:12+00:00",
      "event": "stop",
      "session_start": {
        "ts": "2026-12-10T12:45:00+00:00",
        "format": "antigravity",
        "injected_chars": 1482,
        "truncated": false
      },
      "stop": {
        "ts": "2026-12-10T12:46:12+00:00",
        "format": "antigravity",
        "shims_refreshed": true
      }
    }
    ```

--------------------------------------------------------------------------------

## Alternatives Considered

### Alternative A: Monolithic Spine A Release (Phases A1, A2, and A3 Together)

*   **Pros**: Locks SQLite v3 schemas, `status_report()` telemetry fields, UI card rewrites across MCP App and VS Code, semantic cache partitioning, and `llama-server` support in a single coordinated change.
*   **Cons**: Bundles database migrations, compression pipeline changes, two TypeScript UI codebases, cache schema changes, and a new HTTP runtime into one large diff with an expanded review surface and elevated regression risk.
*   **Reason for Rejection**: Phased staging (A1 -> A2 -> A3) delivers standalone zero-Ollama compression, scrubbing, fidelity checks, and rollback-safe storage immediately in Phase A1 while keeping each design and implementation review narrow.

### Alternative B: Deterministic-Only Compression (Drop Local-LLM Overlays Entirely)

*   **Pros**: Zero local model latency, zero hallucination risk, no fidelity gate logic, and identical behavior on every machine regardless of GPU hardware.
*   **Cons**: Discards optional intent, risk, and root-cause synthesis for users who already run Ollama locally and want concise narrative digests on large diffs or multi-file failures.
*   **Reason for Rejection**: Deterministic skeleton + optional fidelity-verified local LLM overlay gives CPU-only/offline users full deterministic functionality while letting local-LLM users keep verified narrative summaries with automatic fallback on any check failure.

### Alternative C: LLM-First Compression with LLM-as-a-Judge Validation or Corrective Retries

*   **Pros**: Could catch semantic nuances beyond deterministic path or polarity checks and might recover from occasional formatting or path errors on a second attempt.
*   **Cons**: Slow (at least doubles local-LLM call count and latency), non-deterministic, prone to correlated errors when the same small model judges its own output, and fails entirely without a local model running.
*   **Reason for Rejection**: Deterministic-first extraction preserves diff and log evidence without Ollama, and immediate fail-closed fallback on rule failure avoids multi-second retry loops with unreliable recovery.

### Alternative D: Writing Hook Observability Directly to SQLite or Using a Flat Single-Event `last_hook.json`

*   **Pros**: Centralizes hook metrics in `.ai-context/local/telemetry.db` alongside other telemetry, or avoids read-modify-write merging in a flat JSON file.
*   **Cons**: Opening SQLite for writes inside `hooks.py` adds startup latency and Windows WAL lock contention on the IDE hook fast path; a flat single-event JSON file causes `stop` hook executions to clobber `session-start` injection details (`injected_chars`, `truncated`).
*   **Reason for Rejection**: A pure-stdlib fail-open atomic `.ai-context/local/last_hook.json` with bounded non-blocking lock and separate `session_start` and `stop` slots preserves the sub-50 ms startup target, avoids SQLite lock contention, and prevents `stop` events from clobbering startup receipts.

### Alternative E: Counting Full Raw `git diff` (Including Lockfiles and Assets) as `raw_est_tokens`

*   **Pros**: Matches raw `git diff` stdout length directly and credits lockfile/minified stripping inside `net_tokens_saved`.
*   **Cons**: A one-line dependency update touching `uv.lock` or `package-lock.json` inflates stored `net_tokens_saved` by 50,000–200,000 tokens, distorting cumulative savings numbers when users audit telemetry.
*   **Reason for Rejection**: Measuring post-noise, pre-truncation code-diff tokens keeps stored savings tied to source, config, test, and documentation diffs.

### Alternative F: Ephemeral-Logs-Only Captures (Omitting Diffs) or Capturing Every Passing Check

*   **Pros**: Skipping diff captures saves disk space by relying on `git diff`; capturing every passing check creates a complete raw trace of all runs.
*   **Cons**: Omitting diff captures loses the exact unstaged diff snapshot as soon as the developer edits or resets files; capturing every short passing `ruff`/`pytest` run rapidly fills the 50-file / 10 MB capture cap and evicts useful failure logs.
*   **Reason for Rejection**: Capturing all logs, failing or oversized local checks, and scrubbed post-exclusion `compress diff` runs (while skipping short passing checks and handoff distillation calls) preserves reversibility without churning retention caps.

### Alternative G: Single Unified Rendered Brief Everywhere or In-Place `DiffSummary` Enrichment

*   **Pros**: One rendering function across `compress diff`, `handoff generate`, and `resume --distill`, or a single schema without an optional `summary` field.
*   **Cons**: Merging full hunk headers and capture pointers into `SESSION_STATE.json.ai_brief` exceeds `hooks.py`'s 3,200-character startup cap on medium diffs; forcing deterministic extraction into `DiffSummary`/`LogSummary` Pydantic caps (`max_length=25` files, `max_length=4` root causes) truncates extra error clusters and hunk context.
*   **Reason for Rejection**: Keeping `outcome.skeleton` separate from optional `outcome.summary` and `compact_brief` lets `compress diff`/`compress log` emit full evidence skeletons while `handoff generate` and `resume --distill` stay compact under the 3,200-character startup hook limit.

### Alternative H: Subprocess Coupling to External Tools (`rtk`, `ccusage`) or Native Libraries (`tree-sitter`, `llama-cpp-python`)

*   **Pros**: Offloads log filtering or AST parsing to external tools or compiled bindings.
*   **Cons**: Violates `ai-wrap`'s 4-dependency pure-Python core (`typer`, `httpx`, `pydantic`, `rich`), introduces cross-platform wheel/C++ build breakage, and couples core commands to third-party CLI output formats.
*   **Reason for Rejection**: Pure-Python deterministic extractors cover `ai-wrap`'s diff and log filtering natively with zero added runtime dependencies or subprocess coupling.

--------------------------------------------------------------------------------

## Risks & Mitigations

*   **Regex secret-redaction ceiling and local capture sensitivity:**
    *   *Risk:* `filtering.py`'s built-in `_SECRET_PATTERNS` regexes use heuristic matching; non-standard tokens (e.g., `github_pat_*`, Slack `xox[baprs]-*`, `Authorization: Basic/Token`, `X-Api-Key:`) or partial PEM diff hunks missing `-----END ...-----` headers can pass unredacted into persisted `.ai-context/local/logs/captures/*.log` files.
    *   *Mitigation:* Strip ANSI escape codes before regex matching (`strip_ansi()` -> `scrub_secrets()`), keep `_SECRET_PATTERNS` unchanged in Phase A1 while treating regex redaction as defense-in-depth alongside secret-file exclusion across both source and destination rename paths (`.env*`, `*.pem`, `*.key`, `*secret*`, `credentials.json`), anonymize secret-exclusion notes, create captures atomically with POSIX `0600` permissions, and cap file retention (`50` files / `10 MB`).
*   **Cloud agent context inflation from full-capture reads:**
    *   *Risk:* An IDE agent following `Raw scrubbed log: <capture_path>` could read an entire 500 KB capture file into cloud context rather than a targeted slice, negating token savings.
    *   *Mitigation:* Emit exact `[capture lines C1-C2]` line ranges per cluster so agents request bounded line ranges (`StartLine`/`EndLine`), and enforce a 500 KB per-file cap.
*   **Dual-coordinate line labels on oversized (`> 500 KB`) log captures:**
    *   *Risk:* When a scrubbed log exceeds 500 KB and middle lines are trimmed, error clusters in the omitted middle are absent from the capture file, and tail line numbers differ from original stream line numbers.
    *   *Mitigation:* Perform UTF-8 newline-aligned trimming first, remap retained head/tail clusters to `[capture lines C1-C2]` matching the saved capture file 1:1, and explicitly mark middle-only clusters `[orig lines L1-L2; omitted from 500KB capture]` so agents never request invalid line ranges.
*   **Hybrid token expansion on 250–500 token error-dense inputs:**
    *   *Risk:* Because `min_llm_tokens = 250` and `no_net_reduction` evaluates the untrimmed overlay alone against `raw_est_tokens`, `skeleton + overlay` can exceed `raw_est_tokens` up to `cfg.budget_tokens` on 250–500 token inputs dense with error lines.
    *   *Mitigation:* Partition the combined output under one shared `cfg.budget_tokens` envelope (~55% skeleton / ~45% overlay) so hybrid runs never emit `2x budget_tokens`, and clamp telemetry `net_tokens_saved = max(0, raw_est_tokens - emitted_est_tokens)`.
*   **Fidelity gate precision/recall and error-anchor blind spots:**
    *   *Risk:* Unfamiliar build tools may emit failure lines outside the anchor regexes (falling back to head/tail slices), and `any()` signature matching can pass if an LLM mentions one warning signature while omitting a second fatal error.
    *   *Mitigation:* Expand anchor patterns for `ai-wrap`'s default toolchains (`pytest`, `ruff`, `flake8`, `mypy`, `eslint`, `rustc`, `tsc`, `go test`, `npm ERR!`), enforce strict non-zero `exit_code` polarity (blocking `"unknown"`/`"low"`/empty severities), and always include the deterministic skeleton alongside any verified overlay.
*   **Cross-version SQLite access and Windows hook lock contention:**
    *   *Risk:* Existing v0.8.5 processes do not acquire `.lock` files during DB initialization, and Windows file locking on `last_hook.json` could stall IDE startup if blocking locks are used.
    *   *Mitigation:* Wrap v3 SQLite DDL inside explicit `BEGIN IMMEDIATE` + `PRAGMA busy_timeout` under `file_lock()`, keeping columns backward-compatible with v0.8.5; guard `last_hook.json` updates with a pure-stdlib non-blocking lock bounded to `<= 15 ms` total retry wait that fails open on contention or `OSError`.

--------------------------------------------------------------------------------

## Non-Functional Requirements

*   **Security & Privacy:**
    *   Excluded secret files (`.env*`, `*.pem`, `*.key`, `*secret*`, `credentials.json`) and binaries are dropped by `noise_reason()` *before* building diff skeletons or writing diff capture files, with secret-category filenames anonymized in exclusion notes.
    *   `strip_ansi()` runs *before* `scrub_secrets()` on all log inputs, `run_tier0` outputs, and capture files prior to emission or disk write.
    *   Uninitialized repositories (no `.ai-context/`) receive zero filesystem writes under `.ai-context/`, preventing `ai-wrap` from creating untracked local files or telemetry databases inside uninitialized repositories.
    *   Capture eviction and pruning operate only on regular `.log` files directly inside `.ai-context/local/logs/captures/`, skipping symlinks and preserving `.ai-context/local/logs/hooks.log`.
    *   SQLite `compression_runs.fidelity_warning` stores only bounded rule codes (`<= 120` chars), never repository paths or LLM output fragments.
*   **Performance & Latency:**
    *   `hooks.py` `session-start` and non-drifted `stop` fast paths remain pure Python standard library with zero third-party imports and zero SQLite writes (`target: < 50 ms` IDE hook overhead, `<= 15 ms` lock wait budget).
    *   Deterministic diff and log skeleton extraction runs in pure Python with zero network calls (`target: < 25 ms` on a 5,000-line input).
    *   Inputs below `min_llm_tokens` (250 tokens) bypass Ollama, avoiding multi-second local-LLM calls on small diffs or logs.
    *   Capture storage is bounded at 500 KB/file (`DEFAULT_MAX_CAPTURE_BYTES = 512_000`), 50 files, and 10 MB total per repository.
*   **Rollout & Rollback:**
    *   Local SQLite v3 migration adds only `NOT NULL DEFAULT ...` columns to `compression_runs` under a cross-process file lock and `BEGIN IMMEDIATE`. Because v0.8.5 checks `if cur_ver < 2:` before migrating and names columns explicitly in queries and inserts, downgrading to v0.8.5 reads and writes a v3 database without data loss.
    *   Existing `status_report()["roi"]` keys and numeric types remain untouched, preserving backward compatibility with already-installed VS Code extensions and MCP App bundles until Phase A2.
    *   Users can force deterministic-only mode per invocation via `--deterministic` (CLI) or `deterministic=True` (MCP) without changing repository or global configuration.

--------------------------------------------------------------------------------

## Implementation & Enhancement Progress

| Item | Status | Notes |
| :--- | :--- | :--- |
| Phase A1 Stage 1: core primitives, extractors & unit tests | Complete (100% branch cov on captures/skeleton/fidelity) | `config.py`, `filtering.py`, `captures.py`, `skeleton.py`, `fidelity.py`, `schemas.py`, `service.py` |
| Phase A1 Stage 2: SQLite v3, pruning & hooks | Complete (`_migrate_local_schema`, history/capture pruning, `last_hook.json` receipts; hook purity subprocess test) | `telemetry/db.py`, `telemetry/history.py`, `hooks.py` |
| Phase A1 Stage 3: pipeline wiring, CLI, MCP, E2E | Complete (E2E `--strict --use-dev`: 72 PASS / 0 WARN / 0 FAIL; full pytest green) | `diff_compressor.py`, `log_compressor.py`, `tier0.py`, `cli.py`, `cli_monitors.py`, `mcp/tools.py`, tests, `scripts/e2e_lifecycle.py` |
| Future: Phase A2 (UI telemetry, cache partitioning, config locking, model pickers) | Planned | Separate design doc; see [verifiable-local-offload.md](verifiable-local-offload.md) |
| Future: Phase A3 (`llama-server` / OpenAI-compatible backend) | Planned | Separate design doc |
| Future: Spine B (Marketplace publishing, `.vsix` releases, `AGENTS.md`, README) | Deferred | Separate distribution brief |

--------------------------------------------------------------------------------

## Additional Resources

*   Umbrella brainstorm RFC: [verifiable-local-offload.md](verifiable-local-offload.md)
*   Architecture guardrails (`D5` boundary): [ARCHITECTURE.md](../../.ai-context/ARCHITECTURE.md)
*   Architectural decisions (`D-0007`, `D-0009`): [DECISIONS.md](../../.ai-context/DECISIONS.md)

--------------------------------------------------------------------------------

## Future Improvements

*   **Phase A2 (separate design doc):** Plain-English additive `offload` telemetry in `status_report()`, UI overhauls across Antigravity MCP App, VS Code Webview, and proxy dashboard, `Send handoff to chat` in-DOM preview/confirm drawer, unambiguous `Switch IDE` vs. cooldown controls, embedding-model-partitioned semantic cache (`cache/semantic.py`), `file_lock` around global `config.toml` writes, and CLI/UI installed-model pickers (`ai-wrap models`, `app_probe_models`).
*   **Phase A3 (separate design doc):** 4-method `LocalRuntime` HTTP protocol (`compress/backend.py`) adding optional capability-gated `llama-server` / OpenAI-compatible local server support alongside Ollama.

--------------------------------------------------------------------------------

## Detailed Implementation Plan

Implementation is partitioned into **three ordered, independently buildable and testable stages**. Each stage must leave `uv run pytest` and `uv run ruff check .` passing on its completed scope before advancing, and expanded flow functions (`run_diff_compression`, `run_log_compression`, `run_check`, `_connect_path`, `handle_stop`) must be decomposed into single-purpose helpers to satisfy Ruff's `C90` (`max-complexity = 10`) limit.

---

### Stage 1: Core Compression Primitives, Extractors & Unit Tests

**Scope:** Items 1–7 (`config.py`, `filtering.py`, `captures.py`, `skeleton.py`, `fidelity.py`, `schemas.py`, `service.py`) plus unit test coverage (`tests/test_skeleton_fidelity.py`, `tests/test_filtering.py`).

#### 1. `src/aiorch/config.py` (Modify)
*   **Type / Scope**: Python Configuration Schema (`CompressionConfig`)
*   **Proposed Changes**:
    *   Add `min_llm_tokens: int = Field(default=250, ge=0)` to `CompressionConfig` (keeping machine-local capture retention limits as module constants in `captures.py` rather than adding machine-local caps to git-tracked `.ai-context/config.toml`).
    *   Retain `_replace_with_retry` and `atomic_write_text` unchanged (global config file locking remains deferred to Phase A2).
*   **Rationale**: Centralizes the small-input bypass threshold in repo config without breaking existing `.ai-context/config.toml` files or mixing machine-local disk caps into git-tracked configuration.

#### 2. `src/aiorch/compress/filtering.py` (Modify)
*   **Type / Scope**: Python Core Module (**must remain 100% Python stdlib** — imported by `hooks.py` on the startup fast path)
*   **Proposed Changes**:
    *   Add `strip_ansi(text: str) -> str`: strips ANSI CSI/OSC escape sequences (`\x1b\[[0-9;?]*[ -/]*[@-~]` and OSC `\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)`).
    *   Move `truncate_log(text: str, budget_tokens: int) -> tuple[str, list[str]]` here from `log_compressor.py` (re-exported by `log_compressor.py` for existing callers) so `skeleton.py` and `tier0.py` can reuse it without circular imports.
    *   Add `normalize_path(path: str, *, case_fold: bool | None = None, strip_git_prefix: bool = False) -> str`: converts `\` to `/`, strips repeated leading `"./"` via `while p.startswith("./"): p = p[2:]` (fixing the existing `.lstrip("./")` dotfile bug on `.github/...`), strips at most one leading `"a/"` or `"b/"` only when `strip_git_prefix=True` (avoiding aliasing real top-level `a/` or `b/` repository directories during `working_set` matching), and applies `.casefold()` when `(os.name == "nt") if case_fold is None else case_fold`. Update `_normalize_path()` to call `normalize_path(path, case_fold=False, strip_git_prefix=False)` and update `_priority_tier()` (`filtering.py:159`) to `name.lower().startswith("dockerfile")`.
    *   In `split_diff()` / `filter_and_truncate()`: check `noise_reason()` against both the destination (`b/`) path and any `a/` header or `rename from` / `copy from` source path (reusing `_unquote_git_path()` for quoted paths), excluding the file if either matches (preventing secret-file exclusion bypasses via `git mv .env.prod backup.txt`).
    *   Anonymize secret-category exclusion notes in `filter_and_truncate()`: when `reason` is in `{"secret/env file", "private key/cert", "secret/credentials file"}`, append `f"excluded <secret file> ({reason})"` instead of exposing `f.path` (preserving `tests/test_filtering.py:42` reason-fragment assertions).
    *   Add `raw_est_tokens: int = 0` and `kept_files: list[DiffFile] = field(default_factory=list)` to `FilteredDiff`.
    *   In `filter_and_truncate()`, run `scrub_secrets()` on each kept `DiffFile.patch` *before* populating `kept_files` (replacing the patch string on copied/scrubbed `DiffFile` objects) and compute `raw_est_tokens = sum(estimate_tokens(f.patch) for f in scrubbed_kept)` after noise/binary exclusion and *before* `max_files` capping or per-file truncation. Keep `kept_paths = [f.path for f in kept[: len(patches)]]` unchanged for existing tests.
*   **Rationale**: Preserves `hooks.py` stdlib purity, prevents secret-file rename bypasses and filename leakage, eliminates `skeleton.py <-> log_compressor.py` cycles, fixes dotfile and `Dockerfile` priority matching, and provides scrubbed pre-truncation patches and `raw_est_tokens`.

#### 3. `src/aiorch/compress/captures.py` (Create)
*   **Type / Scope**: Python Core Module (D5-safe, stdlib + `aiorch.state.store.context_dir` / `LOCAL_DIR`)
*   **Proposed Changes**:
    *   Define module constants `DEFAULT_MAX_CAPTURE_BYTES = 512_000`, `DEFAULT_MAX_CAPTURE_FILES = 50`, `DEFAULT_MAX_CAPTURE_TOTAL_BYTES = 10_485_760`, and `@dataclass class CaptureSlice`: `text: str`, `truncated: bool`, `head_lines: int`, `omitted_lines: int`, `tail_orig_start: int`, `banner_lines: int`.
    *   `captures_dir(root: Path) -> Path`: returns `context_dir(root) / LOCAL_DIR / "logs" / "captures"`.
    *   `bound_capture_text(scrubbed_text: str, *, max_bytes: int = DEFAULT_MAX_CAPTURE_BYTES) -> CaptureSlice`:
        *   Normalizes `\r\n` and bare `\r` to `\n` and splits strictly on `"\n"` (never `.splitlines()`), matching `build_log_skeleton()`.
        *   If `len(normalized.encode("utf-8")) <= max_bytes`, returns `CaptureSlice(text=normalized, truncated=False, ...)`.
        *   Otherwise computes the omission banner (`"... (<N> lines / <B> bytes omitted from 500KB capture by ai-wrap) ...\n"` — omitting any leading `\n` when the head slice ends with `\n`, and deriving `banner_lines = banner.count("\n")`). If `max_bytes <= len(banner.encode("utf-8"))`, truncates raw UTF-8 bytes to `max_bytes` with `errors="ignore"` and sets `head_lines = 0` and `tail_orig_start = total_lines + 1`.
        *   For normal oversized logs, splits the remaining byte budget 20% head / 80% tail on raw UTF-8 bytes, snaps head backward to `b"\n"` and tail forward after `b"\n"` *before* decoding (`0x0A` never appears inside multi-byte UTF-8 sequences), decodes with `errors="ignore"`, and computes exact `head_lines`, `omitted_lines`, `tail_orig_start`, and `banner_lines`. If a giant single line lacks `b"\n"` in either slice, byte-truncates with `errors="ignore"` and sets `head_lines = 0` and `tail_orig_start = total_lines + 1` so invalid coordinate remapping is skipped.
    *   `write_capture(root: Path, *, kind: Literal["diff", "log", "tier0"], scrubbed_text: str, max_bytes: int = DEFAULT_MAX_CAPTURE_BYTES, max_files: int = DEFAULT_MAX_CAPTURE_FILES, max_total_bytes: int = DEFAULT_MAX_CAPTURE_TOTAL_BYTES) -> tuple[str | None, CaptureSlice]`:
        *   Returns `(None, CaptureSlice(...))` immediately if `not context_dir(root).is_dir()` (uninitialized-repo guard).
        *   Validates `max_total_bytes >= max_bytes` (clamping `max_bytes = min(max_bytes, max_total_bytes)` if needed).
        *   Generates filename `YYYYMMDDTHHMMSSZ-<kind>-<secrets.token_hex(3)>.log` inside `captures_dir(root)` (`mkdir(parents=True, exist_ok=True)`). On POSIX (`os.name != "nt"`), creates the file atomically via `os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)` wrapped in `os.fdopen(..., "w", encoding="utf-8", newline="\n")` (no umask exposure window and no symlink following); on Windows, opens UTF-8 with `newline="\n"`. Calls `_evict_captures(cap_dir, keep=target, max_files=max_files, max_total_bytes=max_total_bytes)`.
        *   `_evict_captures(...)` iterates direct non-symlink `.log` children excluding `keep`, sorts by `(stat.st_mtime_ns, path.name)` ascending, unlinks oldest until count `<= max_files` and total bytes `<= max_total_bytes`, and ignores per-file `OSError` (`FileNotFoundError` / Windows `PermissionError`).
        *   Wraps disk writes in `try ... except OSError:` (fail-open: returns `(None, slice_info)` on disk error). Returns `(f".ai-context/local/logs/captures/{target.name}", slice_info)`.
    *   `prune_captures(root: Path, *, cutoff_ts: float | None) -> int`: returns `0` if `not captures_dir(root).is_dir()`; unlinks direct non-symlink `.log` files with `mtime < cutoff_ts` (or all `.log` files when `cutoff_ts is None`), ignoring per-file `OSError` and never touching `../hooks.log`.
*   **Rationale**: Provides bounded, UTF-8/newline-safe, POSIX `0600` atomic capture storage with line-mapping metadata (when newline-aligned), no self-eviction, and fail-open behavior under disk or concurrency errors.

#### 4. `src/aiorch/compress/skeleton.py` (Create)
*   **Type / Scope**: Python Core Module (pure functions, `cp1252`-safe ASCII output)
*   **Proposed Changes**:
    *   Import `truncate_log` from `aiorch.compress.filtering`.
    *   Share compiled failure-anchor regexes (`FAILURE_ANCHOR_RES`) covering: `Traceback \(most recent call last\):`, `^\s*(?:FAILED|FAIL)\s+`, `--- FAIL:`, `^\s*panic:`, `^\s*npm ERR!`, `\b(?:AssertionError|SyntaxError|TypeError|ValueError|RuntimeError|KeyError|AttributeError|ImportError|ModuleNotFoundError|FileNotFoundError|OSError)\b`, `\bException:`, `\berror\[E\d+\]`, `\berror TS\d+`, `:\d+:\d+:\s+[A-Z]+\d+\b` (Ruff/flake8), `:\d+:(?:\d+:)?\s+error:` (mypy/eslint/tsc), `(?:^|\s)ERROR(?:\s|:|\[|$)` (excluding passing counters such as `0 errors` / `PASSED`), `Command not found`, and `timed out`.
    *   `build_diff_skeleton(kept_files: list[DiffFile], *, notes: list[str], capture_path: str | None, budget_tokens: int) -> str`:
        *   Computes per-file `+added/-deleted` counts from `DiffFile.patch`, explicitly ignoring `+++ ` and `--- ` diff header lines.
        *   Lists all kept files in priority-tier order first, then emits `@@ ... @@` hunk headers in priority order up to `budget_tokens`, appending `... (+N files / +M hunks omitted)` if truncated, `notes` (if any), and `Raw scrubbed diff: <capture_path>` when present.
    *   `build_compact_diff_brief(kept_files: list[DiffFile], *, notes: list[str], max_chars: int = 2400) -> str`: builds compact deterministic summary (`Changed files` + `+add/-del` counts + filtered notes, hard-capped at `max_chars` with `... (truncated)` suffix).
    *   `build_log_skeleton(clean_text: str, *, budget_tokens: int, capture_path: str | None, capture_slice: CaptureSlice | None = None) -> tuple[str, list[str]]`:
        *   Normalizes `\r\n` and bare `\r` to `\n` and splits strictly on `"\n"` (`lines = normalized.split("\n")`, never `.splitlines()`). Returns `("", [])` if empty.
        *   Scans for `FAILURE_ANCHOR_RES` matches, expands `-2/+4` line windows, merges overlapping intervals into contiguous clusters, and normalizes cluster bodies for deduplication by stripping trailing whitespace and collapsing repeated runs (`repeated N times`).
        *   Maps each cluster's `[orig_start, orig_end]` coordinates using `capture_slice`:
            *   If `capture_path is None or capture_slice is None or not capture_slice.truncated`: label `[lines L1-L2]`.
            *   If `orig_end <= capture_slice.head_lines`: label `[capture lines L1-L2]`.
            *   If `orig_start >= capture_slice.tail_orig_start`: remap by `offset = capture_slice.head_lines + capture_slice.banner_lines - (capture_slice.tail_orig_start - 1)` and label `[capture lines C1-C2]`.
            *   If spanning or inside the omitted middle (or when `tail_orig_start > len(lines)` after a giant-line fallback): label `[orig lines L1-L2; omitted from 500KB capture]`.
        *   When clusters exceed `budget_tokens`: keeps the first and last clusters first (or as many leading clusters + final cluster as fit, truncating an oversized single cluster with `... (+N lines omitted)`), appends a skeleton note (`"log skeleton truncated: omitted K cluster(s) to fit budget"`) to returned `skel_notes: list[str]`.
        *   If no error anchors match, emits deterministic head (20%) + tail (80%) slices labeled with mapped line ranges and adds `"no failure anchors matched; emitted head/tail slices"` to `skel_notes`.
        *   Appends `Raw scrubbed log: <capture_path>` when `capture_path` is present. Uses ASCII punctuation (`->`, `-`) only.
    *   `extract_log_prompt_context(clean_text: str, *, input_budget_tokens: int) -> tuple[str, list[str]]`: builds error-cluster extracts (expanded `-4/+8` around `FAILURE_ANCHOR_RES`) up to `input_budget_tokens` for the LLM user prompt, falling back to `truncate_log()` when no anchors match or for oversized single clusters.
*   **Rationale**: Eliminates `git diff --stat` exposure of excluded secret filenames/counts in diff summaries, synchronizes capture line coordinates on `> 500 KB` logs, supports default Tier 0 linters, and avoids wasting LLM prompt tokens on non-error noise.

#### 5. `src/aiorch/compress/fidelity.py` (Create)
*   **Type / Scope**: Python Core Module (pure deterministic validators)
*   **Proposed Changes**:
    *   Re-export / call `normalize_path` from `aiorch.compress.filtering`.
    *   `extract_rename_sources(kept_files: list[DiffFile]) -> set[str]`: parses `^rename from (.+)$` lines from kept patches (reusing `_unquote_git_path()` from `filtering.py`) so citing old names of renamed files passes path grounding.
    *   `extract_error_signatures(clean_log: str) -> set[str]`: extracts primary failure tokens from `FAILURE_ANCHOR_RES`-matched lines (`Exception`/`Error` class names, `E####`/`TS####`, Ruff/flake8 codes, `FAILED <node>`, `--- FAIL: <test>`, `panic:`).
    *   `check_diff_fidelity(summary: DiffSummary, valid_paths: list[str] | set[str], *, raw_est_tokens: int, pre_trim_overlay_tokens: int, case_fold: bool | None = None) -> tuple[list[str], list[str]]`:
        *   Returns `(warnings, rule_codes)`. Rule codes are bounded identifiers (`"missing_files"`, `"hallucinated_path"`, `"no_net_reduction"`); warnings hold human-readable details (e.g., `f"hallucinated_path: {p}"`).
        *   Normalizes `valid_paths` (all post-exclusion `kept_files` paths + `extract_rename_sources(kept_files)`) with `strip_git_prefix=False` (since `_parse_diff_header_path()` and `rename from` are already repo-relative), and accepts an LLM-cited path `p` when either `normalize_path(p, strip_git_prefix=False)` or `normalize_path(p, strip_git_prefix=True)` is in the normalized `valid_paths` set (so real top-level `a/` or `b/` directories are never stripped from ground truth). Fails `"no_net_reduction"` iff `pre_trim_overlay_tokens >= raw_est_tokens`.
    *   `check_log_fidelity(summary: LogSummary, *, error_signatures: set[str], exit_code: int | None = None, raw_est_tokens: int, pre_trim_overlay_tokens: int) -> tuple[list[str], list[str]]`:
        *   Returns `(warnings, rule_codes)` using bounded rule codes (`"missing_error_signature"`, `"exit_code_polarity"`, `"missing_root_causes"`, `"no_net_reduction"`).
        *   Checks `"missing_error_signature"` when `error_signatures` is non-empty and none appear (case-insensitively) in any `root_causes` (`cause` + `evidence`).
        *   Checks non-zero exit polarity with explicit parentheses: `if exit_code is not None and exit_code != 0:` fail `"exit_code_polarity"` if `summary.severity.strip().lower() in {"info", "ok", "pass", "none", "success", "unknown", "low", ""}` and fail `"missing_root_causes"` if `not summary.root_causes`.
        *   Checks `"no_net_reduction"` iff `pre_trim_overlay_tokens >= raw_est_tokens`.
*   **Rationale**: Aligns fidelity rules with full post-exclusion diff paths, renames, non-zero exit polarity (`"unknown"` default), and Locked Decision 4's overlay-only net-reduction check, while separating human-readable warnings from metadata-only SQLite rule codes.

#### 6. `src/aiorch/compress/schemas.py` (Modify)
*   **Type / Scope**: Python Core Module (Structured Schemas & Non-Empty Budget Trimming)
*   **Proposed Changes**:
    *   Update `_trim_field(...) -> bool` to return `True` when truncation occurred and `False` otherwise.
    *   Add `enforce_budget_with_notes(summary: DiffSummary | LogSummary, budget_tokens: int, *, error_signatures: set[str] | None = None) -> tuple[DiffSummary | LogSummary, list[str]]`:
        *   For `LogSummary`: pops `fix_options`; if `error_signatures` is non-empty and `root_causes[0]` lacks any signature while a later entry has one, promotes the first signature-bearing entry to index `0` before popping trailing `root_causes[1:]`; trims `cause` before `evidence` on `root_causes[0]` if `evidence` carries a matched signature, otherwise trims `evidence` then `cause`, **retaining `root_causes[0]`** unconditionally.
        *   For `DiffSummary`: pops `risks`, then trailing `files[1:]`, then trims `test_notes`/`intent` and `files[0].change` while **retaining `files[0]`**.
        *   Builds explicit omission descriptions (`"budget trimmed: omitted 2 risk(s), 1 file(s); truncated test_notes"`) using counts and `_trim_field()` booleans.
    *   Keep `enforce_budget(summary, budget_tokens)` as a backward-compatible wrapper calling `enforce_budget_with_notes(summary, budget_tokens)[0]`.
    *   Do **not** add `CompressionOutcome` renderers to `schemas.py` (avoiding circular imports with `service.py`).
*   **Rationale**: Prevents silent evidence deletion, preserves matched error signatures across trimming, and maintains clean acyclic module layering.

#### 7. `src/aiorch/compress/service.py` (Modify)
*   **Type / Scope**: Python Core Module (`CompressionOutcome`, Outcome Renderers, Shared Hybrid Orchestrator)
*   **Proposed Changes**:
    *   Define `OFFLINE_NOTE_PREFIX = "local LLM unavailable:"`.
    *   Update `CompressionOutcome` dataclass with defaults on **all** fields so field ordering never raises `TypeError`:
        *   `summary: DiffSummary | LogSummary | None = None`
        *   `stats: RunStats = field(default_factory=RunStats)`
        *   `model: str = "deterministic"`
        *   `input_est_tokens: int = 0`
        *   `attempts: int = 0`
        *   `notes: list[str] = field(default_factory=list)`
        *   `skeleton: str = ""`
        *   `compact_brief: str = ""`
        *   `mode: Literal["deterministic", "hybrid", "deterministic_fallback"] = "deterministic"`
        *   `fidelity_status: Literal["not_applicable", "passed", "failed"] = "not_applicable"`
        *   `fidelity_warnings: list[str] = field(default_factory=list)`
        *   `fidelity_rule_codes: list[str] = field(default_factory=list)`
        *   `raw_est_tokens: int = 0`
        *   `emitted_est_tokens: int = 0`
        *   `net_tokens_saved: int = 0`
        *   `capture_path: str | None = None`
        *   `budget_omissions: list[str] = field(default_factory=list)`
    *   Add `render_compression_output(outcome: CompressionOutcome) -> str` here: renders `outcome.skeleton`, plus `render_diff_brief(outcome.summary)` (without `notes=` so diff filtering notes inside `skeleton` are not duplicated) or `render_log_brief(outcome.summary)` when `outcome.summary` is present, plus `outcome.budget_omissions`, `outcome.fidelity_warnings`, and any notes in `outcome.notes` not already present inside `outcome.skeleton` (for both diff and log runs, including `OFFLINE_NOTE_PREFIX` notices) — all in `cp1252`-safe ASCII.
    *   Add `render_handoff_brief(outcome: CompressionOutcome, *, max_chars: int = 2400) -> str` here: renders `render_diff_brief(outcome.summary, notes=outcome.notes)[:max_chars]` when `isinstance(outcome.summary, DiffSummary)`, otherwise returns `outcome.compact_brief[:max_chars]` (or `outcome.skeleton[:max_chars]` if `compact_brief` is empty).
    *   Add shared helper `run_hybrid_overlay(..., client_factory: Callable[[], OllamaClient] = make_client)` executing (`HybridRequest.skeleton_builder` may return `str` or `(str, skeleton_notes)`; skeleton notes are merged into `outcome.notes` without dropping the offline notice):
        *   Deterministic bypass when `deterministic=True` or `raw_est_tokens < min_llm_tokens`.
        *   `active_client = client or client_factory()` inside `try ... except OllamaError as exc:` (preserving existing `monkeypatch.setattr("aiorch.compress.{diff,log}_compressor.make_client", ...)` tests, with `if owns_client and active_client is not None: active_client.close()` in `finally:`), appending `f"{OFFLINE_NOTE_PREFIX} {exc}; returned deterministic skeleton"` to `outcome.notes` on failure.
        *   Pre-trim fidelity check, post-pass shared-budget trimming (`skeleton_budget = int(budget_tokens * 0.55)`, `overlay_budget = budget_tokens - skeleton_budget`), fail-closed fallback (rebuilding skeleton at 100% `budget_tokens`), setting `outcome.model` and `RunMetrics.model` to `"deterministic"` on the 3 zero-attempt paths (`attempts == 0`) and the resolved `model` name on the 2 Ollama-invoked paths (`attempts >= 1`), `emitted_est_tokens = estimate_tokens(render_compression_output(outcome))`, `net_tokens_saved = max(0, raw_est_tokens - emitted_est_tokens)`, and `if context_dir(root).is_dir(): record_run(...)` per the 5-path execution state table below.

**5-Path Execution State Table:**

| Path | `mode` | `fidelity_status` | `summary` | `attempts` | `stats` | `RunMetrics.status` | `RunMetrics.error` | `net_tokens_saved` |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| Forced `--deterministic` | `"deterministic"` | `"not_applicable"` | `None` | `0` | `RunStats()` | `"ok"` | `""` | `max(0, raw - emit)` |
| `< min_llm_tokens` (250) | `"deterministic"` | `"not_applicable"` | `None` | `0` | `RunStats()` | `"ok"` | `""` | `max(0, raw - emit)` |
| `OllamaError` caught | `"deterministic"` | `"not_applicable"` | `None` | `0` | `RunStats()` | `"ok"` | `str(exc)[:300]` | `max(0, raw - emit)` |
| Hybrid fidelity pass | `"hybrid"` | `"passed"` | trimmed overlay | `>= 1` | Ollama `stats` | `"ok"` | `""` | `max(0, raw - emit)` |
| Hybrid fidelity fail | `"deterministic_fallback"` | `"failed"` | `None` | `>= 1` | Ollama `stats` | `"ok"` | `""` | `max(0, raw - emit)` |

*   **Rationale**: Prevents `CompressionOutcome` dataclass field-ordering `TypeError` and avoids circular imports with `schemas.py`, eliminates orchestration duplication between `diff_compressor.py` and `log_compressor.py`, preserves existing test monkeypatches, and keeps Ruff McCabe complexity under 10.

**Stage 1 Verification Gate:** Create `tests/test_skeleton_fidelity.py` (testing `captures.py`, `skeleton.py`, `fidelity.py`, and `enforce_budget_with_notes()`) and update `tests/test_filtering.py` (verifying `raw_est_tokens`, secret rename exclusion, anonymized secret exclusion notes, and dotfile/Dockerfile `normalize_path`). Run `uv run pytest tests/test_skeleton_fidelity.py tests/test_filtering.py` and `uv run ruff check src/aiorch/compress/captures.py src/aiorch/compress/skeleton.py src/aiorch/compress/fidelity.py src/aiorch/compress/filtering.py src/aiorch/compress/schemas.py src/aiorch/compress/service.py src/aiorch/config.py`.

---

### Stage 2: Local SQLite v3 Persistence, Pruning & Pure-Stdlib Hooks

**Scope:** Items 8–10 (`telemetry/db.py`, `telemetry/history.py`, `hooks.py`) plus unit tests (`tests/test_telemetry.py`, `tests/test_history_manager.py`, `tests/test_hooks.py`).

#### 8. `src/aiorch/telemetry/db.py` (Modify)
*   **Type / Scope**: Python SQLite Persistence & Schema Migration
*   **Proposed Changes**:
    *   Bump `LOCAL_SCHEMA_VERSION = 3`.
    *   Refactor `SCHEMA` (`PHASE3_SCHEMA` + `compression_runs`) and `GLOBAL_SCHEMA` into explicit single-statement DDL tuples (`_LOCAL_DDL_STATEMENTS`, `_GLOBAL_DDL_STATEMENTS`) while keeping `SCHEMA`/`GLOBAL_SCHEMA` string constants if imported by tests (joining the tuples).
    *   Add 6 additive columns to `compression_runs` and `_LOCAL_COMPRESSION_EXTRA_COLS`:
        *   `mode TEXT NOT NULL DEFAULT 'hybrid'`
        *   `fidelity_status TEXT NOT NULL DEFAULT 'not_applicable'`
        *   `raw_est_tokens INTEGER NOT NULL DEFAULT 0`
        *   `emitted_est_tokens INTEGER NOT NULL DEFAULT 0`
        *   `net_tokens_saved INTEGER NOT NULL DEFAULT 0`
        *   `fidelity_warning TEXT NOT NULL DEFAULT ''`
    *   Implement `_migrate_local_schema(conn)`: inspects `PRAGMA table_info(compression_runs)` and issues `ALTER TABLE compression_runs ADD COLUMN ...` only for missing columns.
    *   Update `_connect_path()`:
        *   Acquire `file_lock(resolved.with_suffix(".lock"))` whenever `needs_check` is true.
        *   Inside the lock, unconditionally read `cur_ver = int(conn.execute("PRAGMA user_version;").fetchone()[0])` (removing the stale pre-lock `existed` skip).
        *   If `cur_ver < target_ver`: run `conn.execute("PRAGMA journal_mode=WAL;")` **outside** any transaction, then execute `conn.execute("BEGIN IMMEDIATE")`, execute every statement in `_LOCAL_DDL_STATEMENTS` or `_GLOBAL_DDL_STATEMENTS`, run `_migrate_local_schema(conn)` / `_migrate_global_schema(conn)`, execute `conn.execute(f"PRAGMA user_version = {target_ver};")`, and `conn.commit()` (calling `conn.rollback()` on exception).
    *   Extend `RunMetrics` with `mode: str = "hybrid"`, `fidelity_status: str = "not_applicable"`, `raw_est_tokens: int = 0`, `emitted_est_tokens: int = 0`, `net_tokens_saved: int = 0`, `fidelity_warning: str = ""` (truncating `fidelity_warning[:120]`), and persist all 6 columns in `record_run()`.
    *   Update CLI-only `roi_summary(root)` query to `COALESCE(SUM(CASE WHEN raw_est_tokens > 0 THEN net_tokens_saved ELSE prompt_tokens + eval_tokens END), 0)` so deterministic runs display net tokens kept local instead of `0 tokens kept local`. Leave `status_report()["roi"]` and `savings_daily` queries unchanged until Phase A2.
*   **Rationale**: Fixes multi-statement DDL and Python 3.12 transaction hazards, eliminates the pre-lock `existed` race, fixes CLI `ai-wrap status` zero-token reporting, and remains backward-compatible with v0.8.5.

#### 9. `src/aiorch/telemetry/history.py` (Modify)
*   **Type / Scope**: Python Telemetry Query & Pruning Service
*   **Proposed Changes**:
    *   Define `_MODE_TAGS = {"deterministic": "det", "hybrid": "hyb", "deterministic_fallback": "fallback"}` (falling back to `str(r["mode"])[:8]`).
    *   Update `_compression_rows()` to select `mode, fidelity_status, raw_est_tokens, emitted_est_tokens, net_tokens_saved` and return:
        *   `"tokens"`: `int(r["emitted_est_tokens"] or 0)` when `raw_est_tokens > 0`, falling back to `int(r["prompt_tokens"] or 0) + int(r["eval_tokens"] or 0)` for legacy v2 rows.
        *   `"summary"` (kept `<= 60` chars so `cli_monitors.py:125` never truncates vital fields): `f"{r['kind']} [{mode_tag}] {r['raw_est_tokens']}->{r['emitted_est_tokens']}t saved={r['net_tokens_saved']}t"` (falling back to legacy format when `raw_est_tokens == 0`).
        *   Additive keys `mode`, `fidelity_status`, `raw_est_tokens`, `emitted_est_tokens`, `net_tokens_saved`.
    *   Update `prune_history(root, *, older_than="30d", include_global=True) -> dict[str, int]`:
        *   Initialize counts with `"savings_daily": 0, "captures": 0`.
        *   When `db_path(root).exists()`, delete `savings_daily` rows (`DELETE FROM savings_daily` when `older_than.strip().lower() == "all"`, else `WHERE day < ?` using `cutoff_dt.strftime("%Y-%m-%d")`).
        *   Always run `prune_captures(root, cutoff_ts=None if is_all else cutoff_dt.timestamp())` independently of `db_path(root).exists()`, preserving `.ai-context/local/logs/hooks.log`.
*   **Rationale**: Surfaces deterministic and hybrid savings concisely in `ai-wrap history` and cleans up `savings_daily` rows and capture files completely.

#### 10. `src/aiorch/hooks.py` (Modify)
*   **Type / Scope**: Pure-Stdlib IDE Lifecycle Hook Fast Path (**zero imports of `aiorch.config`, `pydantic`, `httpx`, `typer`, or `rich`**)
*   **Proposed Changes**:
    *   In `_read_last_verification(root)`, replace `f"file:{db_file}?mode=ro"` with `f"{db_file.resolve().as_uri()}?mode=ro"` and catch `(sqlite3.Error, OSError, ValueError)`.
    *   Update `_format_session_brief(root) -> tuple[str, bool]` returning `(brief, truncated)`.
    *   Add pure-stdlib bounded-retry non-blocking lock helper `_hook_receipt_lock(lock_path)` using `fh.seek(0)` + `msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)` / `msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)` on Windows and `fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)` on POSIX, polling with `0.003s` sleeps up to `15 ms` total before raising `TimeoutError` (caught fail-open).
    *   Add pure-stdlib `_update_hook_receipt(root: Path, *, slot: Literal["session_start", "stop"], data: dict) -> None`:
        *   Returns immediately if `not (root / ".ai-context").is_dir()`.
        *   Ensures `(root / ".ai-context" / "local").mkdir(parents=True, exist_ok=True)`.
        *   Under `_hook_receipt_lock(...)`, reads existing `last_hook.json` (verifying `isinstance(existing, dict)`, defaulting missing/corrupt/non-dict JSON to `{}`), updates `schema_version: 1`, top-level `ts`/`event`, and `slot`, writes via `tempfile.NamedTemporaryFile(dir=..., delete=False)` (closing before `os.replace`, brief Windows retry `<= 10 ms` total, unlinking temp file inside `except BaseException:`).
        *   Outer `try ... except (OSError, TimeoutError, ValueError): pass` ensures fail-open exit `0`.
    *   In `handle_session_start(payload, *, fmt="auto")`: compute `resolved_fmt = _detect_format(payload, fmt)`; if `brief` is non-empty, call `_update_hook_receipt(root, slot="session_start", data={"ts": now_iso, "format": resolved_fmt, "injected_chars": len(brief), "truncated": truncated})`.
    *   Update signature `def handle_stop(payload: dict, *, fmt: str = "auto") -> dict:` and forward `fmt=args.format` from `run_hook_cli`.
    *   In `handle_stop`: return `{}` early only on re-entrancy (`stop_hook_active` or `continuationActive`) or `root is None`. Compute `refreshed = False`; if `_managed_shim_paths(root)` is non-empty and `SESSION_STATE.json` parses cleanly and `_git_drifted(root, state)` is true, call `refreshed = bool(refresh_existing_shims(root))`. Always write `_update_hook_receipt(root, slot="stop", data={"ts": now_iso, "format": _detect_format(payload, fmt), "shims_refreshed": refreshed})`.
*   **Rationale**: Fixes `#`/`%` URI errors, eliminates read-modify-write lost updates without exceeding `< 50 ms` hook latency, ensures `stop` receipts record even when no managed shims exist, and enforces pure-stdlib fast paths.

**Stage 2 Verification Gate:** Update `tests/test_telemetry.py` (v2->v3 locked migration, concurrent processes, v0.8.5 explicit-column compatibility, `roi_summary()`), `tests/test_history_manager.py` (deterministic/v2 `_compression_rows()`, `savings_daily` and capture pruning with/without DB, `hooks.log` preservation), and `tests/test_hooks.py` (`#`/`%` paths, dual-slot `last_hook.json` including no-shim `stop` and non-dict JSON recovery, fail-open on unwritable path, and a fresh-subprocess `sys.modules` check proving `pydantic`/`httpx`/`typer`/`rich`/`aiorch.config` are never loaded on `session-start` or non-drifted `stop`). Run `uv run pytest tests/test_telemetry.py tests/test_history_manager.py tests/test_hooks.py` and `uv run ruff check src/aiorch/telemetry/db.py src/aiorch/telemetry/history.py src/aiorch/hooks.py`.

---

### Stage 3: Pipeline Wiring, CLI, MCP, E2E & Regression Suites

**Scope:** Items 11–18 (`diff_compressor.py`, `log_compressor.py`, `tier0.py`, `cli.py`, `cli_monitors.py`, `mcp/tools.py`, `tests/conftest.py`, existing test suites, and `scripts/e2e_lifecycle.py`).

#### 11. `src/aiorch/compress/diff_compressor.py` (Modify)
*   **Type / Scope**: Python Core Service (`run_diff_compression`)
*   **Proposed Changes**:
    *   Add keyword arguments `deterministic: bool = False` and `write_capture_file: bool = True` to `run_diff_compression(...)`.
    *   Remove `collect_stat()` import and call from `diff_compressor.py` (leaving `diffsource.collect_stat()` untouched in `diffsource.py` for backward compatibility). Use a two-step summary/budget pass: first scan post-exclusion `split_diff()` files to estimate filtered file-stat line tokens and subtract that reserve from `cfg.input_budget_tokens` before calling `filter_and_truncate(...)`; after `filter_and_truncate(...)` returns, build the final secret-safe file summary string annotating files absent from `filtered.kept_paths` as `(stat only; patch omitted for budget)`. Update `SYSTEM_PROMPT` to instruct verbatim relative paths from the file list.
    *   Guard empty diffs on `if not filtered.kept_files:` (instead of `if not filtered.text.strip():`, so diffs whose patches exceed a tiny budget still produce a skeleton).
    *   Capture `raw_est_tokens = filtered.raw_est_tokens`. If `write_capture_file` is True, write `"\n".join(f.patch for f in filtered.kept_files)` via `write_capture(root, kind="diff", ...)` (no-op if uninitialized).
    *   Build `compact_brief = build_compact_diff_brief(filtered.kept_files, notes=filtered.notes, max_chars=2400)` and define a `skeleton_builder(budget)` closure calling `build_diff_skeleton(filtered.kept_files, notes=filtered.notes, capture_path=capture_path, budget_tokens=budget)`.
    *   Delegate to `run_hybrid_overlay(..., client_factory=make_client)` in `service.py` (validating `check_diff_fidelity(summary, valid_paths=[f.path for f in filtered.kept_files] + list(extract_rename_sources(filtered.kept_files)), ...)` with `pre_trim_overlay_tokens = estimate_tokens(render_diff_brief(summary))`), populating all fields per Item 7's 5-path execution state table.
*   **Rationale**: Eliminates `collect_stat` secret exposure, fixes diff fidelity grounding on truncated diffs and renames, locks every execution path's outcome/telemetry state, and avoids orphaned captures on handoff distillation.

#### 12. `src/aiorch/compress/log_compressor.py` (Modify)
*   **Type / Scope**: Python Core Service (`run_log_compression`)
*   **Proposed Changes**:
    *   Re-export `truncate_log` from `aiorch.compress.filtering` for backward compatibility (`tier0.py:14`, `tests/test_filtering.py:8`).
    *   Add keyword arguments `deterministic: bool = False`, `exit_code: int | None = None`, and `prewritten_capture_path: str | None = None` to `run_log_compression(...)`.
    *   Run `clean_text = scrub_secrets(strip_ansi(log_text)).replace("\r\n", "\n").replace("\r", "\n")` immediately, then check `if not clean_text.strip(): raise CompressorInputError(...)` (so ANSI-only logs fail cleanly).
    *   Compute `raw_est_tokens = estimate_tokens(clean_text)`. Write capture via `write_capture(root, kind="log", scrubbed_text=clean_text, ...)` unless `prewritten_capture_path` is provided (if provided, obtain `CaptureSlice` via `bound_capture_text(clean_text, ...)`).
    *   Extract `error_signatures = extract_error_signatures(clean_text)` and build `prompt_body, prompt_notes = extract_log_prompt_context(clean_text, input_budget_tokens=cfg.input_budget_tokens)`.
    *   Define `skeleton_builder(budget)` calling `build_log_skeleton(clean_text, budget_tokens=budget, capture_path=capture_path, capture_slice=cap_slice)`.
    *   Update `SYSTEM_PROMPT` to require verbatim error codes/classes/failing test names in `evidence` and severity matching any non-zero `Exit code: <N>` included in the user prompt.
    *   Delegate to `run_hybrid_overlay(..., client_factory=make_client)` in `service.py` using Item 7's 5-path execution state table (`pre_trim_overlay_tokens = estimate_tokens(render_log_brief(summary))`).
*   **Rationale**: Ensures ANSI-before-scrubbing hygiene, synchronizes oversized log line ranges, aligns LLM inputs with fidelity checks, and prevents duplicate capture writes from `run_tier0`.

#### 13. `src/aiorch/state/tier0.py` (Modify)
*   **Type / Scope**: Python Core Service (`available_checks`, `run_check`, `Tier0Result`)
*   **Proposed Changes**:
    *   Add `capture_path: str | None = None` to `Tier0Result`.
    *   In `available_checks(root)`: when `load_state(root)` raises `StateError` and `not (context_dir(root) / "config.toml").is_file()`, call `detect_stack(root)` from `aiorch.state.store` instead of defaulting to `"mixed"`.
    *   In `run_check(...)`:
        *   Run `combined = scrub_secrets(strip_ansi(combined)).replace("\r\n", "\n").replace("\r", "\n").strip()` immediately after subprocess completion (so ANSI-wrapped whitespace becomes empty and skips skeleton/compression cleanly).
        *   Move `record_tier0_run(root)` inside `if context_dir(root).is_dir():` alongside `last_verification` persistence.
        *   Compute `is_oversized = estimate_tokens(combined) > 1500`. If `combined` is non-empty and `context_dir(root).is_dir()` and (`returncode != 0` or `is_oversized`), write one capture (`kind="tier0"`), obtaining `(capture_path, cap_slice)`. Skip capture writes for empty or short passing runs.
        *   On `returncode != 0`: if `combined`, build `output, skel_notes = build_log_skeleton(combined, budget_tokens=1500, capture_path=capture_path, capture_slice=cap_slice)` and append `skel_notes` to `notes`.
        *   On `returncode == 0`: build `output, trunc_notes = truncate_log(combined, budget_tokens=1500)`; if `capture_path` is present, append `f"\nRaw scrubbed log: {capture_path}"` to `output` and record `trunc_notes` in `notes`.
        *   When `returncode != 0 and compress_on_fail and combined`: wrap `outcome = run_log_compression(root, combined, exit_code=returncode, prewritten_capture_path=capture_path)` inside `try ... except CompressorInputError:` (existing `_compress_failure` guard), set `compressed_digest = render_log_brief(outcome.summary) + ...` (overlay + budget omissions **only**, **not** `outcome.skeleton`) when `outcome.summary is not None`, or `""` when `outcome.summary is None`, merging `outcome.notes` and `outcome.fidelity_warnings` into `res.notes` with deduplication so `skel_notes` are never repeated.
*   **Rationale**: Applies ANSI-before-secret scrubbing to Tier 0 output, isolates uninitialized repos, removes duplicate skeleton output on `compress_on_fail=True`, and deduplicates capture files.

#### 14. `src/aiorch/cli.py` (Modify)
*   **Type / Scope**: Python CLI Commands (`compress diff`, `compress log`, `handoff generate`, `check`)
*   **Proposed Changes**:
    *   Add `--deterministic` (`bool`, default `False`) flag to `compress diff`, `compress log`, and `handoff generate`, forwarding `deterministic=deterministic` into `run_diff_compression` (`cli.py:332, 395`) and `run_log_compression` (`cli.py:367`).
    *   Update `compress_app`, `compress diff`, `compress log`, and `check --compress-on-fail` help text to describe deterministic-first compression with optional verified local LLM overlays.
    *   In `compress_diff_cmd` and `compress_log_cmd`, print via `console.print(render_compression_output(outcome), markup=False)` (preventing Rich `MarkupError` on `[lines L1-L2]`, `[REDACTED]`, `[E0308]`) and remove the redundant `for note in outcome.notes:` loop (`cli.py:374-375`).
    *   In `handoff_generate` (`cli.py:395`), call `run_diff_compression(root, ref=ref, model_override=model, profile_override=profile, deterministic=deterministic, write_capture_file=False)`, render `brief = render_handoff_brief(outcome)`, and preview with `console.print(Panel(rich_escape(brief), title="AI Diff Brief - preview"))`.
    *   In `check_cmd` (`cli.py:515`), wrap `Panel(rich_escape(res.compressed_digest), title="AI Log Digest")`.
    *   Update `_print_metrics(outcome)` to format `ratio = (outcome.raw_est_tokens / outcome.emitted_est_tokens) if outcome.emitted_est_tokens else 0.0`, display `mode | in~<raw:,> -> out~<emit:,> tok (saved <net:,> tok, <ratio:.1f>x)`, and include `model | ttft ... | total ... | attempts ...` only when `outcome.attempts > 0`.
*   **Rationale**: Exposes `--deterministic`, avoids orphaned handoff diff captures, prevents Rich markup crashes, avoids duplicate note printing, and reports deterministic token savings accurately.

#### 15. `src/aiorch/cli_monitors.py` (Modify)
*   **Type / Scope**: Python CLI Resume Command (`_maybe_distill_diff`)
*   **Proposed Changes**:
    *   Update `_maybe_distill_diff()` (replacing `render_diff_brief(outcome.summary, notes=outcome.notes)  # type: ignore[arg-type]` at `cli_monitors.py:316`) to call `run_diff_compression(resolved, write_capture_file=False)` and store `render_handoff_brief(outcome)` in `state.ai_brief`.
    *   Forward `outcome.fidelity_warnings` and offline fallback notes (`[n for n in outcome.notes if n.startswith(OFFLINE_NOTE_PREFIX)]`, importing `OFFLINE_NOTE_PREFIX` from `aiorch.compress.service`) into `warnings` (and print in yellow when `not as_json`) so `ai-wrap resume --distill --json` continues reporting warnings when Ollama is offline or fails fidelity.
*   **Rationale**: Prevents `AttributeError` offline, enforces the 2,400-char handoff cap, avoids orphaned diff captures, and preserves JSON warning reporting.

#### 16. `src/aiorch/mcp/tools.py` (Modify)
*   **Type / Scope**: Python MCP Tool Registry (`compress_diff`, `compress_log`, `run_tier0`)
*   **Proposed Changes**:
    *   Add `"deterministic": {"type": "boolean", "default": False}` to `compress_diff` and `compress_log` schemas and update descriptions.
    *   Update `_compress_diff()` and `_compress_log()` to pass `deterministic=bool(args.get("deterministic", False))` and return `render_compression_output(outcome)` (removing the manual `**Input truncation:**` append in `_compress_log()`).
    *   Include `"capture_path": res.capture_path` (when non-null) as an additive key in `_run_tier0()` JSON output.
*   **Rationale**: Gives IDE agents parity with CLI `--deterministic`, avoids duplicate notes, and exposes reversible capture pointers over MCP.

#### 17. `tests/conftest.py` (Modify)
*   **Type / Scope**: Pytest Shared Fixtures
*   **Proposed Changes**:
    *   Update `VALID_DIFF_JSON` `files[0].path` from `"src/aiorch/cli.py"` to `"app.py"` to match `git_repo`.
    *   Add shared helpers producing compressible >600-token diffs (multi-hunk bodies) and >600-token failing logs (filler output + traceback/error clusters) so hybrid-mode tests satisfy `pre_trim_overlay_tokens < raw_est_tokens`.
*   **Rationale**: Keeps shared fixtures realistic for fidelity path-grounding and net-reduction testing.

#### 18. Existing Test Suites & E2E Harness (Modify)
*   **Type / Scope**: Regression & End-to-End Integration Suites
*   **Proposed Changes**:
    *   `tests/test_ollama_client.py`: update line 41 assertion from `"src/aiorch/cli.py"` to `"app.py"` to match `VALID_DIFF_JSON`.
    *   `tests/test_cli.py`: update `test_profile_override_and_serve_missing_proxy_extra` to use a >600-token compressible diff so Ollama invocation is exercised.
    *   `tests/test_compress_cli.py`: update `_make_change()` to use the shared >600-token compressible diff helper from `tests/conftest.py` (fixing `test_compress_diff_success_and_roi`, `test_compress_diff_offline_is_clean_error`, and `test_handoff_generate_preserves_human_fields`), update `test_compress_diff_offline_is_clean_error`'s `roi_summary(git_repo)` assertion from `is None` to non-`None` (`"1 run(s)"` since offline fallback records `status="ok"` with deterministic savings), update `test_compress_log_success` to use the >600-token failing log helper, update offline diff/log assertions to exit `0` + deterministic skeleton + capture pointer, update `test_prompt_contains_complete_stat_file_list` (assert filtered file summary instead of `"1 file changed"`, mock grounded `files` list) and `test_ref_flag_injection_rejected_and_zero_commit_repo` (>600-token diff), and add `--deterministic`, fidelity-fallback, small-input bypass, and `handoff generate` compact-brief tests.
    *   `tests/test_tier0.py`: update offline `compress_on_fail=True` test (`test_tier0_allowlist_pass_fail_and_daily_counter`, adding `monkeypatch.setattr("aiorch.compress.log_compressor.make_client", ...)` raising `OllamaOfflineError` or returning an offline `httpx.MockTransport` so the >600-token failing output never hits a live local Ollama daemon; assert skeleton in `output`, empty `compressed_digest`, and offline note in `notes`); add tests for ANSI-wrapped secret redaction, Ruff/mypy failure clusters, non-duplicate skeleton when `compress_on_fail=True`, single-capture deduplication, short passing-check no-capture, oversized passing-check capture pointer, and uninitialized-repo stack auto-detection with zero `.ai-context/` writes.
    *   `tests/test_mcp_server.py`: update `test_compress_diff_tool_uses_local_pipeline` to use a >600-token diff; add `deterministic=True`, offline exit-0 rendering, and `run_tier0` `capture_path` assertions.
    *   `tests/test_resume.py`: update `test_resume_distill_graceful_fallback` to use the >600-token diff helper so both online LLM overlay and offline warning paths execute cleanly, verifying `<= 2,400`-char brief length and forwarded offline warnings.
    *   `scripts/e2e_lifecycle.py`: update `hook()` to pass `--format` on `stop` events too, add offline deterministic `compress diff`/`compress log` assertions, verify `last_hook.json` non-clobbering `session_start` and `stop` (`shims_refreshed`) slots, and seed a synthetic `hooks.log` before `history prune --older-than all` to assert captures clear while `hooks.log` persists.
*   **Rationale**: Updates every affected existing caller test and covers all 5 CUJs end-to-end.

**Stage 3 Verification Gate:** Run the full `Verification Plan` below across all unit, coverage, lint, `D5`/hook-purity, and strict end-to-end integration checks.

---

### Verification Plan

*   **Compilation & Packaging:** `uv sync --extra proxy` and `uv build` (verify wheel includes `compress/captures.py`, `compress/skeleton.py`, `compress/fidelity.py`, and `pyproject.toml` remains at 4 core runtime dependencies).
*   **Unit & Regression Suites:** `uv run pytest` (all suites pass with Ollama stopped; note `tests/test_dashboard.py` binds local loopback TCP sockets and requires loopback network access).
*   **Branch Coverage Gate:** `uv run --with pytest-cov pytest --cov=aiorch.compress.captures --cov=aiorch.compress.skeleton --cov=aiorch.compress.fidelity --cov=aiorch.telemetry.db --cov-branch` (verify 100% branch coverage on `captures.py`, `skeleton.py`, `fidelity.py`, and `_migrate_local_schema()` in `telemetry/db.py` with OS-specific branches verified via `os.name` monkeypatching or platform markers, plus explicit regression tests for all 5 CUJs and v0.8.5 compatibility).
*   **Static Analysis & Formatting:** `uv run ruff check .` and `uv run ruff format --check .` (0 errors including `C90` McCabe complexity `<= 10`, 0 formatting drift).
*   **`D5` & Hook Purity Verification:** Fresh-subprocess `sys.modules` assertions in `tests/test_hooks.py` confirming `pydantic`, `httpx`, `typer`, `rich`, and `aiorch.config` remain absent after `handle_session_start` and non-drifted `handle_stop`, plus `D5` import boundary tests confirming `state/`, `compress/`, `telemetry/`, `mcp/`, and `hooks.py` never import `proxy/` or `router/`.
*   **End-to-End Integration:** `uv run python scripts/e2e_lifecycle.py --strict --use-dev` (0 `FAIL`, 0 `WARN`) and `uv run ai-wrap validate` (repository `.ai-context/` state integrity check).

--------------------------------------------------------------------------------

*Drafted with EGM*
