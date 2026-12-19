# Contributing to `ai-wrap`

Thank you for helping improve `ai-wrap`!

## Development Setup

Prerequisites: Python `>= 3.12`, [`uv`](https://docs.astral.sh/uv/), and `git`.

```bash
uv sync --group dev
uv run ai-wrap --help
```

## Checks & Offline Test Policy

All tests **must run 100% offline** — never require a running Ollama server, network access, or cloud API keys in `tests/`. Mock HTTP/Ollama/provider boundaries with `httpx.MockTransport` (see `tests/conftest.py`).

The suite isolates itself from your machine: `tests/conftest.py` gives every test its own temp working directory, an empty home directory and a fixed git config, and drops inherited `GIT_*`, `AI_WRAP_*` and `*_API_KEY` variables. Your `~/.gitconfig`, git hooks, API keys and the directory you start pytest from do not affect results, including when the suite runs from a git hook or a linked worktree. A test that writes under `~` must request the `user_home` fixture; to trace git inside a test, set `GIT_TRACE` in that test.

```bash
uv run ruff check .
uv run ruff format --check src tests scripts
uv run pytest
uv run ai-wrap validate
uv run python scripts/bench_v1_1.py --strict
```

When modifying `ui/mcp-app/` or `extensions/vscode/`, also rebuild and type-check those packages (`npm run typecheck && npm run build` / `npm run compile`).

## Architecture Guardrails

1. **D5 Subscription Boundary:** Core modules (`aiorch.state`, `aiorch.compress`, `aiorch.cache`, `aiorch.telemetry`, `aiorch.system`, `aiorch.hooks`, `aiorch.mcp`) must **never** import from `aiorch.proxy` or `aiorch.router`, and must never make cloud API calls or require API keys.
2. **D9 Fixed-Point Handoff:** Commits touching only `.ai-context/` are excluded from staleness checks and completed-step appends via git pathspec `:(exclude).ai-context/`.
3. **Human Ownership:** `.ai-context/ARCHITECTURE.md`, `.ai-context/DECISIONS.md`, and human-owned fields of `SESSION_STATE.json` are never overwritten silently after `init`.
4. **Core vs `[proxy]` Extra:** Keep core `pyproject.toml` dependencies minimal (`typer`, `httpx`, `pydantic`, `rich`); `fastapi` and `uvicorn` belong strictly in `[project.optional-dependencies] proxy`.

## Pull Request Checklist

- [ ] `uv run ruff check .` and `uv run ruff format --check src tests scripts` pass (including `C90` complexity <= 10).
- [ ] `uv run pytest` passes offline (including `tests/test_contracts.py` and `tests/test_plugin_bundle.py`) with tests covering new/changed behavior.
- [ ] `uv run ai-wrap validate` passes and D5 / pure-stdlib import boundaries are preserved.
- [ ] UI assets rebuilt (`src/aiorch/mcp/assets/status_app.html` / `extensions/vscode`) if frontend files changed.
- [ ] User-facing docs (`README.md`, `CHANGELOG.md`) and version fields (`python scripts/bump_version.py set X.Y.Z`, then `check`) updated on releases.
- [ ] Architecture/design docs & diagrams (`.ai-context/ARCHITECTURE.md`, `docs/ROADMAP.md`, `.ai-context/DECISIONS.md`) and `.ai-context/HANDOFF.md` + `SESSION_STATE.json` updated to reflect every PR's changes.
- [ ] PRs that change release tooling run the Release workflow's build jobs; it must be green before merge.
- [ ] Publish the final release directly from its `vX.Y.Z` tag; turning a prerelease into a release publishes nothing.
- [ ] All changes land via PRs against `main` (`main` branch protection enforces linear history and all 7 CI checks).
