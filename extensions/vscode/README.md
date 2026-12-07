# ai-wrap VS Code Extension

Lightweight status-bar companion for `ai-wrap`.

## Features

- Displays active routing preset, `.ai-context/HANDOFF.md` freshness (`fresh` or `stale N`), local offload ratio, and active provider cooldowns in the VS Code status bar.
- Reads live status from `ai-wrap serve` (`GET /api/status`) when running and falls back automatically to `ai-wrap status --json` via CLI when the proxy is stopped.
- Click the status-bar item to:
  - Switch routing preset (`max_quality`, `balanced`, `quota_saver`)
  - Update `.ai-context/HANDOFF.md` (`ai-wrap handoff update --yes`)
  - Clear active provider cooldowns (when proxy is running)
  - Open the local proxy dashboard (`http://127.0.0.1:8787/dashboard`)
  - Force a status refresh

## Build & Local Development

```bash
cd extensions/vscode
npm install
npm run compile
```

To package a `.vsix` locally:

```bash
npx @vscode/vsce package
```

## Settings

- `aiWrap.cliPath` (default `"ai-wrap"`): CLI executable name or absolute path.
- `aiWrap.proxyUrl` (default `"http://127.0.0.1:8787"`): Base URL of `ai-wrap serve`.
- `aiWrap.pollIntervalSeconds` (default `15`, min `5`): Background refresh interval.
