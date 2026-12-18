# Spine B: VS Code `.vsix` Release Automation, `AGENTS.md` Interop, Documentation & `v0.9.0` Lockstep Bump

*   **Author:** Sharath Chandra Rushi Kudikala
*   **Status:** Implemented (v0.9.0) — 7/7 EGM Goldfish PASS (0 P0, 0 P1)
*   **Date:** 2026-12-11
*   **Umbrella RFC:** [verifiable-local-offload.md](verifiable-local-offload.md)
*   **Prerequisites:** Spine A — [phase-a1-deterministic-offload.md](phase-a1-deterministic-offload.md) (`87540cd`), [phase-a2-telemetry-ui-controls.md](phase-a2-telemetry-ui-controls.md) (`2dffa6f`), [phase-a3-openai-compat-runtime.md](phase-a3-openai-compat-runtime.md) (`5ffee21`)

--------------------------------------------------------------------------------

## Overview

With **Spine A** (Phases A1–A3) merged on `main`, `ai-wrap` provides deterministic-first diff, build-log, and **Tier 0** (allowlisted deterministic repo check such as `ruff`, `pytest`, or `unittest`) offload skeletons, bounded scrubbed captures, SQLite v3 **two-plane telemetry** (`offload.repo` local tokens kept out of cloud vs. `offload.global` 24-hour tracked cloud usage), partitioned semantic Q&A caching (`semantic_cache.db`), and configurable local runtimes (`ollama`, `openai_compat` / `llama-server`, and deterministic `none`) across the Antigravity IDE MCP App (`25` tools), VS Code extension webview, local proxy `/dashboard`, and CLI.

Three distribution and interoperability gaps were deferred from Spine A into **Spine B**:

1.  **Manual VS Code `.vsix` packaging:** `.github/workflows/ci.yml` compiles `extensions/vscode/` (`tsc -p ./`) and `.github/workflows/release.yml` publishes Python wheels to PyPI, but neither builds/validates `ai-wrap-vscode-*.vsix`, attaches it to GitHub Releases, nor publishes to the VS Code Marketplace / Open VSX Registry. `extensions/vscode/` also lacks Marketplace metadata (`icon`, `galleryBanner`, `bugs`, `keywords`, Marketplace `categories`, and an extension-root `LICENSE`).
2.  **Missing `AGENTS.md` shim target:** `src/aiorch/state/ide_sync.py` (`SHIM_TARGETS`) projects `.ai-context/` rule shims for Claude Code, Cursor, Cline, and GitHub Copilot, and pure-stdlib `src/aiorch/hooks.py` (`_SHIM_CANDIDATES`) refreshes managed shims on turn stop. Tools standardizing on root `AGENTS.md` (OpenAI Codex CLI, OpenCode, Zed, Amp, and multi-agent runners) cannot opt into `.ai-context/` projection or stop-hook refresh.
3.  **Stale `README.md` & `v0.8.5` manifests:** `README.md` still shows pre-Spine-A (`v0.8.5`) documentation (`ollama pull` prerequisite without `none` / `openai_compat` modes, `--from-git` install examples, `18` instead of `25` MCP tools, omitted `usage`/`context`/`history`/`resume`/`models runtime` workflows, and manual extension build steps), and repository manifests remain at `0.8.5`.

Spine B preserves the 4-dependency pure-Python core (`typer`, `httpx`, `pydantic`, `rich`), **D5** module isolation (`state/`, `compress/`, `cache/`, `telemetry/`, `system/`, `hooks.py`, and `mcp/` never import `proxy/` or `router/`), and **D-0007** (no scraping of undocumented private IDE databases; zero cloud validation calls). See [DECISIONS.md](../../.ai-context/DECISIONS.md).

--------------------------------------------------------------------------------

## Locked Decisions (Author-Approved)

1.  **`.vsix` GitHub Release attachment + conditional Marketplace / Open VSX publish:** Package and attach `ai-wrap-vscode-<version>.vsix` to every GitHub Release automatically inside `.github/workflows/release.yml` using `github.token`. Keep `publisher = "ai-wrap"` in `extensions/vscode/package.json`, and run VS Code Marketplace (`VSCE_PAT`) and Open VSX (`OVSX_PAT`) publish steps inside shell guards so releases succeed even before registry tokens exist.
2.  **Opt-in `AGENTS.md` target (`--target agents` / `--all`):** Register `"agents": "AGENTS.md"` in `SHIM_TARGETS` alongside `"copilot"`, NOT in `DEFAULT_TARGETS` (`("claude", "cursor", "cline")`). Never overwrite or delete an unmanaged user-authored `AGENTS.md` without explicit `--force`.
3.  **Lockstep `0.9.0` bump & release notes:** Bump all 7 version manifests from `0.8.5` to `0.9.0` atomically in Stage 2 and add a `[0.9.0]` entry in `CHANGELOG.md` covering Spine A (`A1`–`A3`) and Spine B.

--------------------------------------------------------------------------------

## Critical User Journeys (CUJs)

*   **CUJ 1 — One-File VS Code Installation:** A developer opens the GitHub Release page, downloads `ai-wrap-vscode-0.9.0.vsix` (or installs from VS Code Marketplace / Open VSX once registry secrets are configured), and uses `aiWrap.openDashboard` without installing Node.js or cloning this repository.
*   **CUJ 2 — Non-Destructive `AGENTS.md` Opt-In:** A Codex/OpenCode user runs `ai-wrap sync-ide --target agents` to generate a git-excluded `AGENTS.md` (marked with `<!-- ai-wrap:managed -->`) that refreshes via `ai-wrap resume` and automatically on git drift via stop hooks; if the repository already has a hand-written `AGENTS.md`, `ai-wrap` refuses to overwrite it unless `--force` is passed.
*   **CUJ 3 — Accurate First-Run Documentation:** A new user reads `README.md`, installs from PyPI (`uv tool install ai-wrap`), sees deterministic-first zero-LLM usage (`compress diff`, `models runtime --backend none`) alongside Ollama and OpenAI-compatible runtimes (`llama-server`, split embeddings), and configures their IDE MCP / `.vsix` without hitting outdated flags.

--------------------------------------------------------------------------------

## Goals vs. Non-Goals

### Goals
*   Support opt-in `AGENTS.md` projection (`ai-wrap sync-ide --target agents` / `--all`), `.git/info/exclude` registration, stop-hook refresh via `hooks.py`, managed refresh via `ensure_default_shims()`, `context_budget.py` tracking, and `--clean` safety for unmanaged files.
*   Package a deterministic, Marketplace-compliant `.vsix` from `extensions/vscode/` (`LICENSE`, 128×128 RGBA PNG icon, updated `.vscodeignore`, Marketplace manifest fields), verify `.vsix` ZIP entries in CI, attach `.vsix` to every GitHub Release, and conditionally publish via `VSCE_PAT` and `OVSX_PAT`.
*   Rewrite `README.md` and update `extensions/vscode/README.md`, `plugins/antigravity/README.md`, and `CHANGELOG.md` to match `v0.9.0`.
*   Bump all 7 version manifests lockstep to `0.9.0` in Stage 2 (plus rebuilt `status_app.html`) and enforce parity in packaging and release checks.

### Non-Goals
*   Storing PyPI, VS Code Marketplace, or Open VSX credentials in the repo or executing live `vsce publish` / `ovsx publish` uploads during CI or offline `pytest`.
*   Auto-creating root `AGENTS.md` on `ai-wrap resume` or bare `ai-wrap sync-ide` when a repository has not opted in.
*   Editing historical `docs/designs/phase-a*.md` specs, changing historical `v0.8.5` rollback comments in `src/aiorch/telemetry/db.py:183` / `tests/test_telemetry.py:208`, or adding new Python runtime dependencies.

--------------------------------------------------------------------------------

## Architecture & Detailed Design

```text
Spine B Delivery Pipeline
=========================

1. Repo Interop (Opt-In `AGENTS.md`)
   ai-wrap sync-ide --target agents  ──▶  SHIM_TARGETS["agents"] = "AGENTS.md"
     ├── Requires <!-- ai-wrap:managed --> guard (refuses unmanaged AGENTS.md unless --force)
     ├── Registers "AGENTS.md" in .git/info/exclude (tracked repo stays unmodified)
     ├── hooks.py:_SHIM_CANDIDATES += ("AGENTS.md", False)  [pure-stdlib stop-hook refresh]
     └── context_budget.py iterates SHIM_TARGETS -> measures ide_shim:agents automatically

2. Packaging & Release (`ci.yml` + `release.yml`)
   extensions/vscode/ (LICENSE, media/icon.png, **/* .vscodeignore globs)
     ├── ci.yml (node-checks): npm ci -> tsc --noEmit -> tsc -> @vscode/vsce@4.1.1 -> zipfile verify
     └── release.yml (on GitHub Release published, all 7 manifests + status_app.html == vX.Y.Z):
           ├── build (uv build -> wheel + sdist) -> pypi-publish (PyPI Trusted Publishing)
           └── vsix-release (`needs: [build]`, `permissions: contents: write`):
                 ├── Always: build/verify `.vsix` -> gh release upload --repo "$GITHUB_REPOSITORY" --clobber
                 ├── If $VSCE_PAT non-empty: vsce@4.1.1 publish --packagePath "$VSIX_PATH" --no-dependencies
                 └── If $OVSX_PAT non-empty: ovsx@1.5.0 publish "$VSIX_PATH"

3. Documentation & Atomic Lockstep `0.9.0` Bump (Stage 2)
   README.md + extensions/vscode/README.md + plugins/antigravity/README.md + CHANGELOG.md
   All 7 manifests -> 0.9.0 + rebuild ui/mcp-app -> status_app.html
```

### 1. Opt-In `AGENTS.md` Shim Target (`ide_sync.py`, `hooks.py`, `cli.py`, `mcp/tools.py`)

*   **`src/aiorch/state/ide_sync.py`:**
    *   Update module docstring (`L1`) to reflect Claude, Cursor, Cline, Copilot, and `AGENTS.md`.
    *   Update `SHIM_TARGETS` (`L18-23`) by adding `"agents": "AGENTS.md"`:
        ```python
        SHIM_TARGETS: dict[str, str] = {
            "claude": ".claude/CLAUDE.local.md",
            "cursor": ".cursor/rules/ai-wrap.mdc",
            "cline": ".clinerules/ai-wrap.md",
            "copilot": ".github/copilot-instructions.md",
            "agents": "AGENTS.md",
        }
        ```
    *   Keep `DEFAULT_TARGETS = ("claude", "cursor", "cline")` (`L24`) unchanged. Existing helpers `sync_ide_shims()`, `refresh_existing_shims()`, `ensure_default_shims()`, and `clean_ide_shims()` already iterate `SHIM_TARGETS` generically using `MANAGED_MARKER` (`<!-- ai-wrap:managed -->`):
        *   `ai-wrap sync-ide --target agents` creates managed `AGENTS.md` and adds `AGENTS.md` to `.git/info/exclude` unless `--no-exclude`.
        *   `sync_ide_shims(..., targets=["agents"])` raises `IdeSyncError` if an unmanaged `AGENTS.md` exists (`force=False`).
        *   `ensure_default_shims()` (`L144-166`, called by `ai-wrap resume` and MCP `app_prepare_resume` when syncing cross-IDE context) bootstraps missing `DEFAULT_TARGETS` and refreshes any non-default target on disk only if it already carries `MANAGED_MARKER` (`L157-161`). Thus unmanaged or absent `AGENTS.md` stays untouched, while opt-in managed `AGENTS.md` stays synchronized.
        *   `clean_ide_shims()` removes `AGENTS.md` only when `MANAGED_MARKER` is present (`L178-185`).
*   **`src/aiorch/hooks.py`:**
    *   `_SHIM_CANDIDATES` (`L28-33`) stores `(rel_path, requires_directory)` pairs; `requires_directory=True` protects legacy single-file `.clinerules` from being read as a directory (`L282-285`), whereas `False` applies to other file targets (`claude`, `cursor`, `copilot`) whose parent directory has no legacy single-file collision.
    *   Append `("AGENTS.md", False)` to `_SHIM_CANDIDATES` (`L33`). Stop-hook auto-refresh (`hooks._maybe_refresh_shims` at `L331`, invoked by `hooks.handle_stop` at `L346`) uses only stdlib `Path.is_file` / `read_text` when checking `MANAGED_MARKER` and lazy-imports `ide_sync.refresh_existing_shims` only on git drift when managed shims exist.
*   **`src/aiorch/cli.py`, `src/aiorch/mcp/tools.py` & `src/aiorch/state/context_budget.py`:**
    *   `cli.py:215`: `--target` help interpolates `SHIM_TARGETS` dynamically; update the `sync_ide_cmd` docstring (`L222`) to list `Cline, Copilot, or AGENTS.md`.
    *   `mcp/tools.py:768`: MCP `sync_ide` schema `enum: list(SHIM_TARGETS)` picks up `"agents"` dynamically; update its tool description (`L759-760`) to mention optional `copilot` and `agents` (`AGENTS.md`).
    *   `context_budget.py:91`: iterates `SHIM_TARGETS.items()`, measuring `ide_shim:agents` token footprint when `AGENTS.md` exists.
*   **`tests/test_ide_sync.py`:**
    *   Add offline tests for `AGENTS.md` opt-in creation, `.git/info/exclude`, unmanaged overwrite refusal (`IdeSyncError`), `ensure_default_shims()` (skips absent/unmanaged, refreshes managed), stop-hook refresh via `hooks.handle_stop` / `hooks._maybe_refresh_shims`, `clean_ide_shims()`, `context_budget` inclusion, and the invariant `assert set(SHIM_TARGETS.values()) == {p for p, _ in hooks._SHIM_CANDIDATES}`.

### 2. Automated VS Code `.vsix` Packaging & Conditional Publishing

#### A. Extension Assets & Manifest (`extensions/vscode/`)
*   **`extensions/vscode/LICENSE`:** Copy the exact MIT license text from root `LICENSE`; `@vscode/vsce` requires a `LICENSE` file in the extension root during packaging.
*   **`extensions/vscode/media/icon.png`:** Generate a 128×128 RGBA PNG icon (`< 4 KB`, `#0D1117` slate tile with `#3FB950` emblem) using stdlib `zlib` + `struct` in Python during implementation (VS Code Marketplace rejects SVG icons).
*   **`extensions/vscode/package.json`:** Keep `"version": "0.8.5"` through Stage 1 (so Stage 1 preserves lockstep tests), and add Marketplace metadata while preserving `"displayName": "ai-wrap"`, `"license": "MIT"`, commands, activation events, settings, and scripts (`typecheck`, `compile`, `watch`):
    *   Do not add `@vscode/vsce` to `devDependencies`; invoke `@vscode/vsce@4.1.1` via pinned `npx` in workflows (see Alternative B).
    *   Add/update fields:
        *   `"description"`: summary covering status bar, proxy-free dashboard webview, routing presets, rate-limit **cooldown** (provider pause timer) controls, **capability-gated** (filtered to detected/configured chat or embedding backends) local model pickers, and handoff/resume actions.
        *   `"categories": ["Other", "Machine Learning"]`
        *   `"keywords": ["ai", "mcp", "handoff", "ollama", "llama-server", "claude", "cline", "llm"]`
        *   `"icon": "media/icon.png"`
        *   `"bugs": { "url": "https://github.com/sharathchandrak/ai-wrap/issues" }`
        *   `"galleryBanner": { "color": "#0d1117", "theme": "dark" }`
*   **`extensions/vscode/.vscodeignore`:** Replace root-only wildcard globs (`*.ts`, `*.map`) with recursive globs because `extensions/vscode/tsconfig.json:6,8` sets `"outDir": "out"` and `"sourceMap": true`, emitting `out/*.js.map`, and `@vscode/vsce` evaluates `.vscodeignore` with `minimatch` (`matchBase: false`):
    ```text
    .vscode/**
    src/**
    node_modules/**
    tsconfig.json
    package-lock.json
    **/*.ts
    **/*.map
    **/*.vsix
    .gitignore
    ```
    Only `out/*.js`, `package.json`, `README.md`, `LICENSE`, and `media/icon.png` remain in the packaged `.vsix`.

#### B. CI Packaging Check (`.github/workflows/ci.yml`)
Inside `node-checks` (`ci.yml:79-102`, `node-version: "22"` matching `@vscode/vsce@4.1.1` engine `>= 22`), after `npm run compile` in `extensions/vscode`:
1.  Run `npx --yes @vscode/vsce@4.1.1 package --no-dependencies -o ai-wrap-vscode.vsix`.
2.  Verify `.vsix` contents with Python `zipfile` (lowercasing entry names since `@vscode/vsce@4.1.1` packages `extension/readme.md` and `extension/LICENSE.txt`) and fail if size `>= 500 KB`, required files (`extension/package.json`, `extension/out/extension.js`, `extension/out/dashboard.js`, `extension/readme.md`, `extension/license.txt`, `extension/media/icon.png`) are missing, or forbidden entries (`node_modules/`, `/src/`, `.map`, `package-lock.json`, `tsconfig.json`) are present; unlink `ai-wrap-vscode.vsix` afterward.

#### C. Release Pipeline (`.github/workflows/release.yml`)
Preserve existing `build` and `pypi-publish` jobs (`L1-52`), add explicit top-level `permissions: { contents: read }` (least-privilege baseline alongside job overrides), and make two additive updates:
1.  **Full tag/manifest lockstep guard (inside `build` job):** Before uploading Python dists, run stdlib Python (`ast`/`re` — avoiding `import aiorch` since `build` does not run `uv sync`) to verify `${GITHUB_REF_NAME#v}` matches all **7** manifests listed in Section 4 AND emits `'version:"<tag>"'` in rebuilt `src/aiorch/mcp/assets/status_app.html`.
2.  **Single consolidated `vsix-release` job (`needs: [build]`, `runs-on: ubuntu-latest`, `permissions: { contents: write }`):**
    Consolidates `.vsix` build and release/registry publishing into one job (eliminating redundant runner boot and artifact upload/download), while keeping GitHub Release upload, VS Code Marketplace publish, and Open VSX publish as three independent steps sharing `VSIX_PATH` via `"$GITHUB_ENV"`:
    *   `actions/checkout@v4` + `actions/setup-node@v4` (`node-version: "22"`).
    *   In `extensions/vscode`: `npm ci`, `npm run typecheck`, `npm run compile`, `npx --yes @vscode/vsce@4.1.1 package --no-dependencies -o "ai-wrap-vscode-${GITHUB_REF_NAME#v}.vsix"`, run the Python `zipfile` integrity check, verify `test -f "ai-wrap-vscode-${GITHUB_REF_NAME#v}.vsix"`, and persist `echo "VSIX_PATH=extensions/vscode/ai-wrap-vscode-${GITHUB_REF_NAME#v}.vsix" >> "$GITHUB_ENV"` so all subsequent steps see a non-empty `"$VSIX_PATH"`.
    *   **Always attach `.vsix` to GitHub Release:** Run from repo root:
        ```bash
        gh release upload "$GITHUB_REF_NAME" "$VSIX_PATH" --repo "$GITHUB_REPOSITORY" --clobber
        ```
        with `GH_TOKEN: ${{ github.token }}`. Passing `--repo "$GITHUB_REPOSITORY"` ensures `gh` targets the workflow repository.
    *   **Conditional VS Code Marketplace publish:** Map `VSCE_PAT: ${{ secrets.VSCE_PAT }}` in step `env:` (because GitHub Actions restricts `secrets.*` directly inside `if:`), check `if [ -n "${VSCE_PAT:-}" ]; then`, and execute `npx --yes @vscode/vsce@4.1.1 publish --packagePath "$VSIX_PATH" --no-dependencies`. Skip with an informational log line if unset.
    *   **Conditional Open VSX publish:** Map `OVSX_PAT: ${{ secrets.OVSX_PAT }}` in step `env:`, check `if [ -n "${OVSX_PAT:-}" ]; then`, and execute `npx --yes ovsx@1.5.0 publish "$VSIX_PATH"`. Skip with an informational log line if unset. *(One-time setup note: publishing to Open VSX requires creating namespace `ai-wrap` once via `ovsx create-namespace ai-wrap`.)*

### 3. User-Facing Documentation Refresh

*   **`README.md`:** Rewrite around `v0.9.0` workflows:
    *   **Overview:** Concise summary of cross-IDE `.ai-context/` memory, deterministic-first diff/log skeletons (zero LLM required), two-plane (`This Repo` (`offload.repo`) local work vs. `All Repos` (`offload.global`) tracked cloud) telemetry, and configurable local model enrichment (`ollama`, `openai_compat` / `llama-server`, **split embeddings** where embeddings target a separate runtime/URL from chat, or deterministic `none`).
    *   **Prerequisites & Install:** Lead with PyPI install (`uv tool install ai-wrap`, `uv tool install "ai-wrap[proxy]"`, `uvx ai-wrap --help`) plus `install.sh` / `install.ps1` (without `--from-git` primary framing), noting Ollama / `llama-server` are optional.
    *   **Quickstart & Workflows:** Cover `setup`/`doctor`/`init`/`validate`/`map`, `compress diff|log [--deterministic]` (scrubbed captures under `.ai-context/local/logs/captures/` and deterministic skeleton fallback when local LLM output fails verification or no LLM runtime is configured), `models` / `models set` / `models runtime`, `resume` / lifecycle hooks / `last_hook.json`, `sync-ide` (`claude`, `cursor`, `cline` defaults + opt-in `copilot` and `agents` for `AGENTS.md`), `usage`, `context`, `history`, and `cache`.
    *   **IDE & Web Surfaces:** Document the **25** MCP tools (18 model-facing + 7 `app_*` interactive tools), `ui://ai-wrap/status.html` MCP App (handoff preview drawer, capability-gated pickers filtered to available runtimes), Antigravity plugin (`plugins/antigravity/`), and **VS Code Extension** (`.vsix` download from GitHub Releases or Marketplace/Open VSX, proxy-free dashboard webview, capability-gated model pickers, status bar).
    *   **Optional Failover Proxy (`ai-wrap[proxy]`) & Config Reference:** Concise pointer to `ai-wrap init --global` (replacing current `README.md:146`), documenting `[local_runtime]` (`ollama`, `openai_compat`, `none`, `embed_backend`, `embed_base_url`) alongside `[ollama]`, `[profiles.*]`, `[routing]`, and `[providers.*]` (`anthropic`, `gemini`, `ollama`, `openai_compat`).
    *   **Architecture & Guarantees:** Core 4-dependency boundary, `D5` isolation, `D-0007`, and offline test suite.
*   **`extensions/vscode/README.md`:** Update from the `v0.4`/`v0.8.0` status-bar-only description (`L1-34`) to cover the proxy-free Webview Dashboard (`aiWrap.openDashboard`), capability-gated local model pickers (`ollama` / `openai_compat` / `none`), `aiWrap.resume` (Switch & Resume), cooldown controls, installing from GitHub Release `.vsix` (`code --install-extension ai-wrap-vscode-*.vsix`), and packaging with `npx --yes @vscode/vsce@4.1.1 package --no-dependencies` (using full GitHub URLs instead of repo-relative markdown links so Marketplace/Open VSX pages resolve cleanly).
*   **`plugins/antigravity/README.md`:** Remove the stale `"once published on PyPI"` caveat (`L14`); document `uvx ai-wrap mcp`, dev `--project` override, and automatic hook setup via `ai-wrap setup`.
*   **`CHANGELOG.md`:** Prepend `## [0.9.0] — 2026-12-11` covering **Spine A (Phases A1–A3)** and **Spine B** (`AGENTS.md` opt-in shim, automated `.vsix` GitHub Release / conditional Marketplace & Open VSX workflow, documentation refresh, `v0.9.0` lockstep).

### 4. Atomic Lockstep `0.9.0` Version Bump & Packaging Tests (Stage 2)

Bump `"0.8.5"` -> `"0.9.0"` across all **7** version manifests in Stage 2 and rebuild `status_app.html`:

| File | Target Key / Line | New Value |
| :--- | :--- | :--- |
| `pyproject.toml` | `version = "0.8.5"` (`L3`) | `"0.9.0"` |
| `src/aiorch/__init__.py` | `__version__ = "0.8.5"` (`L3`) | `"0.9.0"` |
| `plugins/antigravity/plugin.json` | `"version": "0.8.5"` (`L4`) | `"0.9.0"` |
| `src/aiorch/plugins/antigravity/plugin.json` | `"version": "0.8.5"` (`L4`) | `"0.9.0"` |
| `extensions/vscode/package.json` | `"version": "0.8.5"` (`L5`) | `"0.9.0"` |
| `ui/mcp-app/package.json` | `"version": "0.8.5"` (`L4`) | `"0.9.0"` |
| `ui/mcp-app/src/app.ts` | `new App({ name: "ai-wrap-status", version: "0.8.5" })` (`L236`) | `"0.9.0"` |
| `src/aiorch/mcp/assets/status_app.html` | Rebuilt from `ui/mcp-app` via `npm run build` | Embedded `0.9.0` (`< 1 MB`) |

Update packaging/extension tests in Stage 2:
*   **`tests/test_packaging.py`:**
    *   Check all **7** manifests in the table above == `"0.9.0"`, AND assert `'version:"0.9.0"'` is present in rebuilt `status_app.html`.
    *   Assert `.github/workflows/ci.yml` includes `@vscode/vsce` packaging verification, and `.github/workflows/release.yml` includes `.vsix` packaging, `gh release upload` with `--repo`, `VSCE_PAT`, and `OVSX_PAT` guards.
*   **`tests/test_vscode_extension.py`:**
    *   Import `__version__` from `aiorch` and assert `pkg["version"] == __version__` (eliminating duplicate hardcoded version literals), plus verify `extensions/vscode/package.json` (`"icon": "media/icon.png"`, `"categories"`, `"bugs"`), `extensions/vscode/LICENSE` matching root `LICENSE`, and `extensions/vscode/media/icon.png` starting with PNG header `b"\x89PNG\r\n\x1a\n"`.

--------------------------------------------------------------------------------

## Alternatives Considered

### Alternative A: Include `AGENTS.md` in `DEFAULT_TARGETS` (`claude`, `cursor`, `cline`)
*   **Pros:** Zero extra command required for Codex/OpenCode users after `ai-wrap resume`.
*   **Cons:** Writes a root-level `AGENTS.md` inside repositories whose maintainers use only IDE-scoped subdirectories (`.claude/`, `.cursor/`, `.clinerules/`), creating unexpected root directory files.
*   **Reason for Rejection:** Keep `"agents": "AGENTS.md"` opt-in like `"copilot"`, refreshing automatically once created with `<!-- ai-wrap:managed -->`.

### Alternative B: Bundle `@vscode/vsce` in `extensions/vscode/devDependencies`
*   **Pros:** Lockfile-pinned version inside `package-lock.json` without `npx --yes`.
*   **Cons:** `@vscode/vsce` adds dozens of transitive npm dependencies into `extensions/vscode/node_modules` and `package-lock.json`, inflating installs and risking `.vsix` leakage if `.vscodeignore` regresses.
*   **Reason for Rejection:** Execute exact pinned `npx --yes @vscode/vsce@4.1.1 package --no-dependencies` in workflows and validate `.vsix` ZIP entries via Python.
*   **Superseded in v1.4.4 (D-0021):** the tools are exact devDependencies in the extension lockfile, run with `npm ci --ignore-scripts` and `npx --no-install`.

### Alternative C: Require `VSCE_PAT` and `OVSX_PAT` as Hard Failure Gates in `release.yml`
*   **Pros:** Fails the release workflow unless PyPI, GitHub Release, VS Code Marketplace, and Open VSX uploads all succeed.
*   **Cons:** Blocks GitHub Release `.vsix` attachment whenever a registry token is unset or expired.
*   **Reason for Rejection:** Always attach `.vsix` to GitHub Releases via `github.token`, and gate Marketplace/Open VSX publish steps on non-empty secret env vars.

--------------------------------------------------------------------------------

## Risks & Mitigations

*   **Missing `LICENSE`, non-PNG icon, or leaked source maps failing `vsce` / CI:** *Mitigation:* Ship exact MIT `extensions/vscode/LICENSE`, generate a valid 128×128 RGBA PNG (`extensions/vscode/media/icon.png`), use recursive `**/*.ts` and `**/*.map` rules in `.vscodeignore`, verify in `tests/test_packaging.py`, and run `@vscode/vsce@4.1.1` + Python `zipfile` checks on every PR in `ci.yml`.
*   **Release workflow quoting, missing git context, or supply-chain drift:** *Mitigation:* Use top-level `permissions: { contents: read }`, consolidate packaging and publishing into `vsix-release` with `actions/checkout@v4`, `actions/setup-node@v4` (`node-version: "22"`), explicit `"$VSIX_PATH"` exported via `"$GITHUB_ENV"` (zero unquoted globs), `--repo "$GITHUB_REPOSITORY"` on `gh release upload`, step-level `env:` + `[ -n "${VAR:-}" ]` guards for `VSCE_PAT`/`OVSX_PAT`, and exact patch pins (`@vscode/vsce@4.1.1`, `ovsx@1.5.0`).
    *Superseded in v1.4.4 (D-0021): the tools are exact devDependencies in the extension lockfile, run with `npm ci --ignore-scripts` and `npx --no-install`.*
*   **Root `AGENTS.md` clobbering user instructions:** *Mitigation:* Opt-in only (excluded from `DEFAULT_TARGETS`), protected by `MANAGED_MARKER` checks across `sync_ide_shims()`, `ensure_default_shims()`, `hooks.py`, and `clean_ide_shims()`, and covered by negative tests.
*   **Partial version bump breaking lockstep:** *Mitigation:* Keep `extensions/vscode/package.json` at `0.8.5` in Stage 1, execute the `0.9.0` bump atomically across all 7 manifests + rebuilt `status_app.html` in Stage 2, and assert all 7 + `status_app.html` in both `tests/test_packaging.py` and `release.yml`.

--------------------------------------------------------------------------------

## Non-Functional Requirements

### Security & Privacy
*   Set workflow-level `permissions: { contents: read }` in `.github/workflows/release.yml`, granting `contents: write` only on `vsix-release` and `id-token: write` only on `pypi-publish` (least privilege). *Superseded in v1.4.4 (D-0021): `contents: write` only on `release-assets`, `id-token: write` only on `pypi-publish`, tokens only in the `vsix-publish` environment.* Never commit registry PATs or print secrets; map tokens via step `env:`; keep `D5` isolation intact and exclude `.ai-context/local/` and `node_modules/` from all build archives.

### Performance & Cold-Start Budget
*   `src/aiorch/hooks.py` remains pure stdlib with zero third-party imports and adds only one constant `(rel_path, requires_directory)` entry (`("AGENTS.md", False)`) to `_SHIM_CANDIDATES`.

### Rollout & Rollback
*   Additive shim target, workflow jobs, documentation refresh, and `0.9.0` lockstep bump require zero SQLite or `config.toml` migrations. Existing `v0.8.x` repositories remain backward-compatible with `v0.9.0` without migration.

--------------------------------------------------------------------------------

## Detailed Phased Implementation Plan

### Stage 1: `AGENTS.md` Interop & VS Code `.vsix` Packaging Assets + Workflows (`v0.8.5` kept lockstep)
*   **Create:** `extensions/vscode/LICENSE`, `extensions/vscode/media/icon.png`
*   **Modify:** `src/aiorch/state/ide_sync.py`, `src/aiorch/hooks.py`, `src/aiorch/cli.py`, `src/aiorch/mcp/tools.py`, `extensions/vscode/package.json` (metadata only, keep `"version": "0.8.5"`), `extensions/vscode/.vscodeignore`, `.github/workflows/ci.yml`, `.github/workflows/release.yml`, `tests/test_ide_sync.py`
*   **Stage 1 Gate:** Pass `uv run ruff check .`, `uv run pytest tests/test_ide_sync.py tests/test_hooks.py tests/test_context_budget.py tests/test_cli.py tests/test_mcp_server.py tests/test_packaging.py tests/test_vscode_extension.py -q`, `npm run typecheck` followed by `npm run compile` in `extensions/vscode/`, and local `.vsix` `zipfile` verification (`npx --yes @vscode/vsce@4.1.1 package --no-dependencies` if npm is reachable; offline YAML/asset validation otherwise).

### Stage 2: User-Facing Docs Refresh, Lockstep `0.9.0` Bump & Release Readiness
*   **Modify:** `README.md`, `extensions/vscode/README.md`, `plugins/antigravity/README.md`, `CHANGELOG.md`, all 7 manifests in Section 4, rebuilt `src/aiorch/mcp/assets/status_app.html`, `tests/test_packaging.py`, `tests/test_vscode_extension.py`, `docs/designs/spine-b-distribution-and-docs.md`, `docs/designs/verifiable-local-offload.md`, `.ai-context/ARCHITECTURE.md`, `.ai-context/DECISIONS.md` (`D-0013` recording opt-in `AGENTS.md` + release automation), `.ai-context/HANDOFF.md`
*   *(Note: Running `npm run compile` in `extensions/vscode/` regenerates gitignored `extensions/vscode/out/*.js` locally for `.vsix` verification without creating tracked changes.)*
*   **Stage 2 Gate:** Pass the full Verification Plan below.

--------------------------------------------------------------------------------

## Verification Plan

All checks run offline with zero cloud API keys:

1.  **Lint & Formatting:** `uv run ruff check .` (`0` errors, `C901 <= 10`) and `uv run ruff format --check` across all modified Python files.
2.  **Full Test Suite:** `uv run pytest -q` (`0` failed, `0` skipped — verifying `0.9.0` lockstep across all 7 manifests + `status_app.html`, `AGENTS.md` shim + `hooks.py` parity, VS Code assets/workflows, and `D5` isolation).
3.  **TS & Bundle Builds:** In `ui/mcp-app/`, run `npm run typecheck` then `npm run build`; in `extensions/vscode/`, run `npm run typecheck` then `npm run compile`.
4.  **Packaging, E2E & Context Integrity:** `uv build` (verified free of `node_modules` and `.ai-context/local/`), `uv run python scripts/e2e_lifecycle.py --strict --use-dev` (`0 FAIL`, `0 WARN`), and `uv run ai-wrap validate`.

--------------------------------------------------------------------------------

## Implementation & Enhancement Progress

| Item | Status | Notes |
| :--- | :--- | :--- |
| Spine A (Phases A1–A3) | Complete (`5ffee21`) | Deterministic offload, telemetry v3, cache v2, OpenAI-compat runtime & UIs |
| Spine B Design & Goldfish Audit | 7/7 Goldfish PASS (0 P0 / 0 P1) | [spine-b-distribution-and-docs.md](spine-b-distribution-and-docs.md) cleared Rounds 1–3 |
| Spine B Stage 1 | Complete | `AGENTS.md` shim + `.vsix` assets/workflows verified (lockstep preserved at `0.8.5` for Stage 1 gate) |
| Spine B Stage 2 | Complete | Docs refresh + atomic `0.9.0` bump across 7 manifests + rebuilt `status_app.html` + full offline gates |

--------------------------------------------------------------------------------

## Additional Resources

*   Umbrella RFC: [verifiable-local-offload.md](verifiable-local-offload.md)
*   Architecture & Decisions: [adr-001-unified-architecture.md](../adr-001-unified-architecture.md), [ARCHITECTURE.md](../../.ai-context/ARCHITECTURE.md), and [DECISIONS.md](../../.ai-context/DECISIONS.md)
*   Workflows: [ci.yml](../../.github/workflows/ci.yml) and [release.yml](../../.github/workflows/release.yml)

--------------------------------------------------------------------------------

## Future Improvements

*   **Registry Secret Onboarding:** Configure `VSCE_PAT` (VS Code Marketplace), `OVSX_PAT` (Open VSX), and run `ovsx create-namespace ai-wrap` once so tagged releases automatically publish `.vsix` to both registries.
*   **External Package Managers (Post-Spine B):** Add Homebrew / Winget manifests referencing GitHub Release / PyPI artifacts once `0.9.x` stabilizes.
