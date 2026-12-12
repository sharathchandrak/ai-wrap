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

`ai-wrap setup` wires the Antigravity `SessionStart` and `Stop` hooks automatically (pass `--shell-guard` to also enable opt-in `PreToolUse` auto-compression hooks). Run `ai-wrap setup` once per machine instead of editing hook files by hand; `ai-wrap doctor` checks whether this plugin's version matches the installed CLI and flags drift after upgrades (run `ai-wrap setup --refresh-ide` to refresh the plugin without altering configured models).
