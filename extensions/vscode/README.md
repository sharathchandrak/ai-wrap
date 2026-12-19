# ai-wrap VS Code Extension

Companion for [`ai-wrap`](https://github.com/sharathchandrak/ai-wrap): a status-bar item and an in-editor dashboard for handoff state, routing presets, cooldowns, and local model settings.

## Features

- **Status bar:** shows the active routing preset, `.ai-context/HANDOFF.md` freshness (`fresh` or `stale N`), local offload ratio, active provider cooldowns, and a rich tooltip with `Warm` freshness, `Shell guard` status, context budget warnings, and per-kind savings.
- **Proxy-free dashboard (`ai-wrap: Open Dashboard`, `aiWrap.openDashboard`):** an interactive webview with the preset switcher, handoff status (with `Shell guard: on|off`, `Warm` snapshot freshness, and collapsible guardrails/working-set/issues), ROI & savings (with per-kind chips `shell`/`tier0`/`diff`/`log`, durable Q&A cache counts, and collapsible context warnings/largest items), providers and cooldowns (with Clear), and Switch & Resume. It reads status from `ai-wrap serve` (`GET /api/status`) when the proxy is running and falls back to `ai-wrap status --json` when it is stopped. An **Open Proxy URL** button appears only when the proxy is live.
- **Local model pickers:** choose the router, coder, and embedding models for the configured runtime (`ollama`, `openai_compat`, or `none`). Pickers only offer what the runtime reports as available; backend, URL, and API-key edits stay in the CLI/`config.toml`.
- **Switch & Resume (`aiWrap.resume`):** syncs IDE rule shims and copies a compact resume brief for the next IDE.
- **Cooldown controls:** mark or clear a subscription/provider cooldown.

## Install

### From a GitHub Release (`.vsix`)

Download `ai-wrap-vscode-<version>.vsix` from the [GitHub Releases](https://github.com/sharathchandrak/ai-wrap/releases) page, then:

```bash
code --install-extension ai-wrap-vscode-<version>.vsix
```

The extension shells out to the `ai-wrap` CLI, so install it first (`uv tool install ai-wrap`).

### From the VS Code Marketplace / Open VSX

When registry tokens are configured for a release, the same `.vsix` is also published to the VS Code Marketplace and Open VSX under the publisher `ai-wrap`.

## Build & Local Development

```bash
cd extensions/vscode
npm ci
npm run typecheck
npm run compile
```

Package a `.vsix` locally (the same locked tool the release workflow uses; `npm ci --ignore-scripts` installs it):

```bash
npm ci --ignore-scripts
npx --no-install vsce package --no-dependencies
```

## Settings

- `aiWrap.cliPath` (default `"ai-wrap"`): CLI executable name or absolute path.
- `aiWrap.proxyUrl` (default `"http://127.0.0.1:8787"`): Base URL of `ai-wrap serve`.
- `aiWrap.pollIntervalSeconds` (default `15`, min `5`): Background refresh interval.

## More

- Project README: https://github.com/sharathchandrak/ai-wrap#readme
- Report issues: https://github.com/sharathchandrak/ai-wrap/issues
- License: MIT
