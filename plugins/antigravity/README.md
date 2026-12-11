# `ai-wrap` Antigravity Plugin

Bundles the `ai-wrap` MCP stdio server, workspace rules, and workflow skill for Antigravity.

## Install Locally

Copy (or symlink/junction) this directory into `~/.gemini/config/plugins/ai-wrap/` (Windows: `%USERPROFILE%\.gemini\config\plugins\ai-wrap\`):

```powershell
New-Item -ItemType Directory -Force "$env:USERPROFILE\.gemini\config\plugins" | Out-Null
Copy-Item -Recurse -Force ".\plugins\antigravity" "$env:USERPROFILE\.gemini\config\plugins\ai-wrap"
```

## MCP server

`mcp_config.json` launches the server with `uvx ai-wrap mcp`, so no separate install is needed. When developing from a local checkout, point `mcp_config.json` at `uv --project <repo-path> run ai-wrap mcp` instead (`ai-wrap mcp config` prints this form).

## Lifecycle hooks

`ai-wrap setup` wires the session-start and stop hooks automatically. Run it once per machine (or `ai-wrap hook install` per repository) instead of editing hook files by hand.
