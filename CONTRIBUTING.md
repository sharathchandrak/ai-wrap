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

```bash
uv run ruff check .
uv run pytest
```

## Architecture Guardrails

1. **D5 Subscription Boundary:** Core modules (`aiorch.state`, `aiorch.compress`, `aiorch.mcp`, `aiorch.telemetry`) must **never** import from `aiorch.proxy` or `aiorch.router`, and must never make cloud API calls or require API keys.
2. **D9 Fixed-Point Handoff:** Commits touching only `.ai-context/` are excluded from staleness checks and completed-step appends via git pathspec `:(exclude).ai-context/`.
3. **Human Ownership:** `.ai-context/ARCHITECTURE.md`, `.ai-context/DECISIONS.md`, and human-owned fields of `SESSION_STATE.json` are never overwritten silently after `init`.
4. **Core vs `[proxy]` Extra:** Keep core `pyproject.toml` dependencies minimal (`typer`, `httpx`, `pydantic`, `rich`); `fastapi` and `uvicorn` belong strictly in `[project.optional-dependencies] proxy`.

## Pull Request Checklist

- [ ] `uv run ruff check .` passes (including `C90` complexity <= 10).
- [ ] `uv run pytest` passes offline with tests covering new/changed behavior.
- [ ] D5 import boundary preserved.
- [ ] User-facing docs (`README.md`, `CHANGELOG.md`) updated if CLI/config behavior changed.
