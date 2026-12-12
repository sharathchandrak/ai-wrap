# Security Policy & Threat Model

## Supported Versions

| Version | Supported |
|---|---|
| `1.3.x` / `1.x` | Yes |
| `< 1.0` | Upgrade to `1.3.x` |

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities. Report suspected vulnerabilities privately to the repository maintainers (or via GitHub Private Vulnerability Reporting once enabled) with reproduction steps and impact details.

## Security & Threat Model

### 1. Localhost Proxy Isolation (`ai-wrap serve`)
- **Loopback-only binding:** `ai-wrap serve` refuses non-loopback bind hosts (only `127.0.0.1`, `localhost`, and `::1` are permitted).
- **DNS rebinding protection:** All HTTP requests are checked against a strict loopback `Host` header allowlist (`403` otherwise).
- **Cross-origin / CSRF protection:** Mutating dashboard/control endpoints (`POST /api/preset`, `POST /api/cooldowns/{provider}/clear`, `POST /api/cooldowns/set`, `POST /api/resume`, `POST /api/models/set`) reject non-loopback `Origin` headers and cross-site `Sec-Fetch-Site` headers (`403`). `/dashboard` also enforces per-request nonced HTTP `Content-Security-Policy` headers and `Cache-Control: no-store`.
- **Multi-user / shared-machine caveat:** The localhost proxy does not enforce per-request bearer authentication on `/v1/chat/completions`. Only run `ai-wrap serve` on trusted single-user workstations.

### 2. Credential Isolation
- Cloud API keys (`ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, or custom `api_key_env`) live **only** in process environment variables or `~/.ai-wrap/credentials.env` (Windows: `%USERPROFILE%\.ai-wrap\credentials.env`).
- Never commit API keys to `.ai-context/config.toml` or any repository file.
- **Recommended file permissions:**
  - macOS / Linux: `chmod 600 ~/.ai-wrap/credentials.env`
  - Windows: Restrict NTFS ACLs on `%USERPROFILE%\.ai-wrap\credentials.env` to your user account only.

### 3. Metadata-Only Telemetry
- `.ai-context/local/telemetry.db` and `~/.ai-wrap/telemetry.db` store routing decisions, timestamps, status codes, token counts, and truncated error strings only — **never** prompts, message bodies, diffs, or API keys.

### 4. Untrusted Repositories & Prompt Injection
- When switching providers, `ai-wrap serve` (and MCP prompt `handoff_brief`) wraps repo-derived handoff content in `<ai-wrap-handoff source="HANDOFF.md" trust="repo-context">...</ai-wrap-handoff>`.
- `ai-wrap compress diff` validates `--ref` arguments to block git option injection (`-` prefixes / whitespace).
- Review `.ai-context/` files before using `ai-wrap serve` or MCP tools inside untrusted third-party repositories.

### 5. Secret Scrubbing, Bounded Captures & `PreToolUse` Shell Guard
- **Pre-storage scrubbing & exclusions:** Deterministic noise/secret filtering (`compress/filtering.py`) excludes `.env*` and private-key files from diffs and scrubs common API keys, bearer tokens, and PEM blocks (`scrub_secrets`) before writing captures or handoffs.
- **Bounded captures:** Raw compress, Tier 0, and `ai-wrap run` logs stored under `.ai-context/local/logs/captures/` are capped at `500 KB` and created with owner-only `0600` permissions on POSIX.
- **Opt-in `PreToolUse` shell guard (`[setup].shell_guard`):** Executes wrapped `ai-wrap run -- <cmd>` commands directly (`shell=False`, no shell interpolation), splits approvals into `allow` (safe read-only `git`/`ruff`) vs. `ask` (allowlisted test/lint runners), and passes through commands with shell metacharacters, banned flags, or non-shell tools untouched.
