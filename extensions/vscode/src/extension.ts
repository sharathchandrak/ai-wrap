import { execFile } from "node:child_process";
import { randomBytes } from "node:crypto";
import * as vscode from "vscode";
import { renderDashboardHtml } from "./dashboard";

interface ProviderStatus {
  model: string;
  cooldown_until: string | null;
  usage_ratio: number;
}

interface LastVerification {
  check: string;
  ok: boolean;
  returncode: number;
  duration_ms: number;
  ts: string;
}

interface HookSessionStartReceipt {
  ts?: string;
  format?: string;
  injected_chars?: number;
  truncated?: boolean;
}

interface WarmContextSummary {
  exists: boolean;
  stale: boolean | null;
  head_match: boolean | null;
  generated_at?: string;
  hot_symbols_count: number;
  hot_symbols_chars: number;
  cached_qa_topics_count: number;
  dirty_files_count: number;
}

interface CompressionKindStats {
  runs: number;
  net_tokens_saved: number;
}

interface CacheSummary {
  entries: number;
  fresh_entries: number;
  scoped_entries: number;
  stale_entries: number;
}

interface ContextWarningDetail {
  code: string;
  target: string;
  category: string;
  message: string;
}

interface ContextBudgetItem {
  name: string;
  category: string;
  tokens: number;
}

interface OffloadInfo {
  repo: {
    tokens_kept_out_of_cloud: number;
    compression_runs: number;
    compression_net_tokens_saved: number;
    compression_local_compute_tokens: number;
    compression_by_kind?: Record<string, CompressionKindStats>;
    tier0_runs: number;
    cache_hits: number;
    cache_tokens_saved: number;
    cache?: CacheSummary;
    local_proxy_tokens: number;
    cloud_proxy_tokens: number;
    proxy_offload_ratio: number | null;
  };
  global: {
    cloud_tracked: boolean;
    cloud_24h_tokens: number;
    cloud_24h_requests: number;
    cloud_24h_cost_usd: number;
    cloud_sources: string[];
  };
}

interface BackendCapabilities {
  backend: "ollama" | "openai_compat" | "none";
  can_pull: boolean;
  can_inspect_loaded: boolean;
  can_switch_model: boolean;
  can_switch_embed: boolean;
  can_embed: boolean;
}

interface ModelsSummary {
  active_profile: string;
  profile_source: string;
  router: string;
  coder: string;
  heavy: string;
  embed_model: string;
  ollama_base_url: string;
  backend?: "ollama" | "openai_compat" | "none";
  base_url?: string;
  embed_backend?: string;
  embed_base_url?: string;
  capabilities?: BackendCapabilities;
  cache_partition?: { model: string; prefix_scheme: string };
}

interface StatusReport {
  version: string;
  preset: string;
  providers: Record<string, ProviderStatus>;
  roi: {
    local_tokens: number;
    cloud_tokens: number;
    offload_ratio: number;
    compression_tokens: number;
    cache_hits: number;
    cache_tokens_saved: number;
    est_cost_saved_usd: number;
  };
  offload?: OffloadInfo;
  models?: ModelsSummary;
  proxy?: { has_cloud_providers?: boolean };
  setup?: { shell_guard: boolean };
  handoff: {
    objective: string;
    next_action: string;
    active_provider: string;
    stale_commits: number;
    last_verification?: LastVerification | null;
    hook_receipt?: { session_start?: HookSessionStartReceipt | null } | null;
    warm_context?: WarmContextSummary | null;
  } | null;
  usage_summary?: { totals_24h?: { total_tokens: number; est_cost_usd: number; sources?: string[] } };
  context_budget?: {
    total_tokens: number;
    utilization_pct: number;
    warning_count?: number;
    warnings?: string[];
    warning_details?: ContextWarningDetail[];
    largest_items?: ContextBudgetItem[];
  };
}

interface ResumePayload {
  root: string;
  has_context: boolean;
  refreshed_shims: string[];
  active_cooldowns: Array<{ provider: string; until: string; reason: string }>;
  warnings: string[];
  brief: string;
}

interface DashboardMessage {
  type: string;
  preset?: string;
  provider?: string;
  duration?: string;
  profile?: string;
  router?: string;
  coder?: string;
  embed_model?: string;
  text?: string;
}

type StatusSource = "proxy" | "cli";

interface FetchedStatus {
  report: StatusReport;
  source: StatusSource;
}

const PRESETS = ["max_quality", "balanced", "quota_saver"] as const;
const SUB_PRESETS = ["cline", "antigravity", "claude", "cursor", "codex", "copilot", "local"] as const;
const DURATIONS = ["1h", "5h", "24h"] as const;
const PROVIDER_NAME_RE = /^[A-Za-z0-9_.-]{1,40}$/;
const PROFILE_NAME_RE = /^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$/;
const MODEL_NAME_RE = /^[A-Za-z0-9][A-Za-z0-9_.:/@-]{0,127}$/;

let statusBarItem: vscode.StatusBarItem | undefined;
let refreshTimer: ReturnType<typeof setInterval> | undefined;
let lastFetched: FetchedStatus | undefined;
let dashboardPanel: vscode.WebviewPanel | undefined;

function getConfig() {
  const cfg = vscode.workspace.getConfiguration("aiWrap");
  const cliPath = cfg.get<string>("cliPath", "ai-wrap").trim() || "ai-wrap";
  const proxyUrl = (cfg.get<string>("proxyUrl", "http://127.0.0.1:8787").trim() || "http://127.0.0.1:8787").replace(
    /\/+$/,
    "",
  );
  const pollIntervalSeconds = Math.max(5, cfg.get<number>("pollIntervalSeconds", 15));
  return { cliPath, proxyUrl, pollIntervalSeconds };
}

function getWorkspaceRoot(): string {
  const folder = vscode.workspace.workspaceFolders?.[0];
  return folder ? folder.uri.fsPath : process.cwd();
}

function execCli(cliPath: string, args: string[], cwd: string, timeoutMs = 15000): Promise<string> {
  return new Promise((resolve, reject) => {
    execFile(cliPath, args, { cwd, timeout: timeoutMs, windowsHide: true }, (err, stdout, stderr) => {
      if (err) {
        let parsedError: string | undefined;
        if (stdout && stdout.trim()) {
          try {
            const parsed = JSON.parse(stdout) as { error?: unknown };
            if (parsed && typeof parsed.error === "string" && parsed.error.trim()) {
              parsedError = parsed.error.trim();
            }
          } catch {
            // Non-JSON stdout falls back to stderr/stdout/err.message below.
          }
        }
        const msg = parsedError || stderr?.trim() || stdout?.trim() || err.message;
        reject(new Error(msg));
        return;
      }
      resolve(stdout);
    });
  });
}

function postToDashboard(message: unknown): void {
  void dashboardPanel?.webview.postMessage(message);
}

async function fetchStatus(workspaceRoot: string): Promise<FetchedStatus> {
  const { cliPath, proxyUrl } = getConfig();
  try {
    const res = await fetch(`${proxyUrl}/api/status`, {
      method: "GET",
      signal: AbortSignal.timeout(1500),
    });
    if (res.ok) {
      const report = (await res.json()) as StatusReport;
      return { report, source: "proxy" };
    }
  } catch {
    // Proxy unavailable; fall back to CLI seamlessly
  }
  const stdout = await execCli(cliPath, ["status", "--json", "--path", workspaceRoot], workspaceRoot);
  const report = JSON.parse(stdout) as StatusReport;
  return { report, source: "cli" };
}

function activeCooldownProviders(report: StatusReport): string[] {
  const now = Date.now();
  return Object.entries(report.providers)
    .filter(([, p]) => p.cooldown_until && Date.parse(p.cooldown_until) > now)
    .map(([name]) => name);
}

function fmtTok(n: number): string {
  if (!n || n <= 0) return "0";
  if (n < 1000) return String(Math.round(n));
  if (n < 1_000_000) return `${(n / 1000).toFixed(1)}k`;
  return `${(n / 1_000_000).toFixed(1)}M`;
}

function formatAgeLabel(tsIso: string | undefined): string | null {
  if (!tsIso) return null;
  const tsMs = Date.parse(tsIso);
  if (!Number.isFinite(tsMs)) return null;
  const secs = Math.max(0, Math.floor((Date.now() - tsMs) / 1000));
  if (secs < 60) return `${secs}s ago`;
  const mins = Math.floor(secs / 60);
  if (mins < 60) return `${mins}m ago`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) return `${hours}h ago`;
  return `${Math.floor(hours / 24)}d ago`;
}

function renderStatusBar(data: FetchedStatus): void {
  if (!statusBarItem) return;
  const { report, source } = data;
  const stale = report.handoff?.stale_commits ?? 0;
  const freshLabel = report.handoff ? (stale > 0 ? `stale ${stale}` : "fresh") : "uninit";
  const roi = report.roi;
  const repoOffload = report.offload?.repo;
  const kept = repoOffload
    ? repoOffload.tokens_kept_out_of_cloud
    : (roi?.local_tokens ?? 0) + (roi?.compression_tokens ?? 0) + (roi?.cache_tokens_saved ?? 0);
  const cooldowns = activeCooldownProviders(report);

  let text = `$(pulse) ai-wrap: ${freshLabel} | ${fmtTok(kept)} kept local`;
  if (cooldowns.length > 0) {
    text += ` | $(clock) ${cooldowns.length}`;
  }
  statusBarItem.text = text;
  statusBarItem.backgroundColor =
    stale > 0 || cooldowns.length > 0 ? new vscode.ThemeColor("statusBarItem.warningBackground") : undefined;

  const md = new vscode.MarkdownString(undefined, true);
  md.isTrusted = false;
  md.appendMarkdown(`**ai-wrap** \`v${report.version}\` *(source: ${source} · preset: ${report.preset})*\n\n`);
  if (report.handoff) {
    md.appendMarkdown(`- **Objective:** ${report.handoff.objective || "_not set_"}\n`);
    md.appendMarkdown(`- **Next action:** ${report.handoff.next_action || "_not set_"}\n`);
    md.appendMarkdown(`- **Active provider:** \`${report.handoff.active_provider}\`\n`);
    md.appendMarkdown(`- **Stale commits:** ${stale}\n`);
    if (report.handoff.last_verification) {
      const v = report.handoff.last_verification;
      md.appendMarkdown(`- **Last Tier 0:** ${v.check} ${v.ok ? "PASS" : "FAIL"} (${v.duration_ms}ms)\n`);
    }
    const ss = report.handoff.hook_receipt?.session_start;
    const hookAge = formatAgeLabel(ss?.ts);
    if (ss && hookAge) {
      const chars = typeof ss.injected_chars === "number" ? ss.injected_chars : 0;
      md.appendMarkdown(
        `- **Startup hook:** ${ss.format || "hook"} (${chars} chars · ${hookAge}${ss.truncated ? " · truncated" : ""})\n`,
      );
    }
    if (report.handoff.warm_context) {
      const w = report.handoff.warm_context;
      if (!w.exists) {
        md.appendMarkdown("- **Warm context:** none\n");
      } else {
        const reason = w.stale ? `${w.head_match === false ? "head drift" : "dirty drift"} · ` : "";
        md.appendMarkdown(
          `- **Warm context:** ${w.stale ? "stale" : "fresh"} (${reason}${w.hot_symbols_count} sym · ${w.hot_symbols_chars}c · ${w.cached_qa_topics_count} Q&A)\n`,
        );
      }
    }
  } else {
    md.appendMarkdown("- `.ai-context/` not initialized in this workspace.\n");
  }
  if (report.setup !== undefined) {
    md.appendMarkdown(`- **Shell guard:** ${report.setup.shell_guard ? "on" : "off"}\n`);
  }

  const tier0Runs = repoOffload?.tier0_runs ?? 0;
  const cacheHits = repoOffload?.cache_hits ?? roi.cache_hits;
  const cacheSaved = repoOffload?.cache_tokens_saved ?? roi.cache_tokens_saved;
  const localCompute = repoOffload?.compression_local_compute_tokens ?? roi.compression_tokens;
  md.appendMarkdown("\n**This Repo · All-Time**\n");
  md.appendMarkdown(
    `- Tokens kept out of cloud: **${kept.toLocaleString()}**\n` +
      `- Local checks run: **${tier0Runs}** · Q&A cache hits: **${cacheHits}** (${cacheSaved.toLocaleString()}t saved)\n` +
      `- Local model compute: ${localCompute.toLocaleString()} tok (on-device, $0)\n`,
  );
  if (repoOffload?.compression_by_kind) {
    const kindParts = Object.entries(repoOffload.compression_by_kind)
      .filter(([, v]) => v.runs > 0)
      .map(([k, v]) => `${k}: ${v.net_tokens_saved.toLocaleString()}t (${v.runs})`);
    if (kindParts.length > 0) {
      md.appendMarkdown(`- Compression by kind: ${kindParts.join(" · ")}\n`);
    }
  }
  if (repoOffload?.cache) {
    const c = repoOffload.cache;
    md.appendMarkdown(
      `- Q&A cache index: ${c.fresh_entries} fresh · ${c.scoped_entries} file-scoped · ${c.stale_entries} stale (${c.entries} total)\n`,
    );
  }
  if (report.context_budget) {
    const cb = report.context_budget;
    const warnCount = cb.warning_count ?? cb.warnings?.length ?? 0;
    md.appendMarkdown(
      `- Context budget: ${cb.total_tokens.toLocaleString()}t (${cb.utilization_pct}%)${warnCount > 0 ? ` · ${warnCount} warning(s)` : ""}\n`,
    );
    for (const d of cb.warning_details ?? []) {
      md.appendMarkdown(`  - \`${d.target}\`: ${d.message}\n`);
    }
  }

  const globalOffload = report.offload?.global;
  const cloudTracked = globalOffload
    ? globalOffload.cloud_tracked
    : Boolean((report.usage_summary?.totals_24h?.total_tokens ?? 0) > 0);
  const cloudTokens = globalOffload
    ? globalOffload.cloud_24h_tokens
    : (report.usage_summary?.totals_24h?.total_tokens ?? 0);
  const cloudCost = globalOffload
    ? globalOffload.cloud_24h_cost_usd
    : (report.usage_summary?.totals_24h?.est_cost_usd ?? 0);
  const cloudSources = globalOffload?.cloud_sources ?? report.usage_summary?.totals_24h?.sources ?? [];
  md.appendMarkdown("\n**All Repos · 24h**\n");
  md.appendMarkdown(
    cloudTracked
      ? `- Tracked cloud usage: ${cloudTokens.toLocaleString()} tok | $${cloudCost.toFixed(4)}` +
          (cloudSources.length ? ` (${cloudSources.join(", ")})\n` : "\n")
      : "- Tracked cloud usage: Not tracked (IDE subscription)\n",
  );

  if (report.models) {
    const m = report.models;
    const backend = m.backend ?? m.capabilities?.backend ?? "ollama";
    const endpoint = (m.base_url ?? m.ollama_base_url) || "disabled";
    const embDesc =
      m.capabilities?.can_embed === false
        ? "disabled (exact cache only)"
        : `${m.embed_backend ?? backend}${m.embed_base_url ? ` @ ${m.embed_base_url}` : ""}`;
    md.appendMarkdown(
      `\n**Local Runtime** (\`${backend}\` · ${endpoint} · profile \`${m.active_profile}\`)\n` +
        `- router \`${m.router}\` · coder \`${m.coder}\` · embed \`${m.embed_model}\` (${embDesc})\n`,
    );
  }
  if (cooldowns.length > 0) {
    md.appendMarkdown(`- **Cooldowns:** ${cooldowns.join(", ")}\n`);
  }
  md.appendMarkdown("\n*Click to open ai-wrap actions*");
  statusBarItem.tooltip = md;
}

async function refreshStatus(showError = false): Promise<void> {
  if (!statusBarItem) return;
  try {
    const data = await fetchStatus(getWorkspaceRoot());
    lastFetched = data;
    renderStatusBar(data);
    postToDashboard({ type: "status", payload: data });
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    statusBarItem.text = "$(warning) ai-wrap: offline";
    statusBarItem.backgroundColor = undefined;
    statusBarItem.tooltip = message;
    postToDashboard({ type: "notice", message: `ai-wrap status failed: ${message}`, error: true, source: "poll" });
    if (showError) {
      void vscode.window.showErrorMessage(`ai-wrap status failed: ${message}`);
    }
  }
}

function assertProviderName(provider: string | undefined): string {
  if (!provider || !PROVIDER_NAME_RE.test(provider)) {
    throw new Error("Invalid provider name (letters, digits, '.', '_', '-' only).");
  }
  return provider;
}

function parseDurationMinutes(raw: string): { minutes: number; normalized: string } | null {
  const m = raw.match(/^\s*(?:(\d+)\s*h)?\s*(?:(\d+)\s*m)?\s*$/i);
  if (!m || (m[1] === undefined && m[2] === undefined)) {
    return null;
  }
  const hours = m[1] ? Number.parseInt(m[1], 10) : 0;
  const mins = m[2] ? Number.parseInt(m[2], 10) : 0;
  const total = hours * 60 + mins;
  if (!Number.isFinite(total) || total < 1 || total > 10080) {
    return null;
  }
  const parts: string[] = [];
  if (hours > 0) parts.push(`${hours}h`);
  if (mins > 0) parts.push(`${mins}m`);
  return { minutes: total, normalized: parts.join("") };
}

function assertDuration(duration: string | undefined): string {
  const parsed = duration ? parseDurationMinutes(duration) : null;
  if (!parsed) {
    throw new Error("Invalid cooldown duration (use e.g. 1h, 5h, 24h, 2h30m, or 45m; max 168h).");
  }
  return parsed.normalized;
}

async function initializeWorkspaceWithCline(root: string): Promise<boolean> {
  const { cliPath } = getConfig();
  await execCli(cliPath, ["init", "--path", root], root);
  await execCli(cliPath, ["sync-ide", "--path", root, "--target", "cline"], root);
  await refreshStatus(true);
  void vscode.window.showInformationMessage("Initialized .ai-context/ and .clinerules/ai-wrap.md for Cline.");
  return true;
}

async function promptInitializeIfMissing(root: string): Promise<boolean> {
  const action = await vscode.window.showInformationMessage(
    "No .ai-context/ found in this workspace.",
    "Initialize .ai-context/ + Cline shim",
  );
  if (action === "Initialize .ai-context/ + Cline shim") {
    return initializeWorkspaceWithCline(root);
  }
  return false;
}

async function applyPreset(preset: string): Promise<"proxy" | "cli"> {
  if (!(PRESETS as readonly string[]).includes(preset)) {
    throw new Error(`Unknown preset '${preset}'.`);
  }
  const { cliPath, proxyUrl } = getConfig();
  try {
    const res = await fetch(`${proxyUrl}/api/preset`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ preset }),
      signal: AbortSignal.timeout(1500),
    });
    if (res.ok) return "proxy";
  } catch {
    // Fall back to CLI
  }
  await execCli(cliPath, ["preset", preset], getWorkspaceRoot());
  return "cli";
}

async function clearProviderCooldown(provider: string): Promise<"proxy" | "cli"> {
  const { cliPath, proxyUrl } = getConfig();
  try {
    const res = await fetch(`${proxyUrl}/api/cooldowns/${encodeURIComponent(provider)}/clear`, {
      method: "POST",
      signal: AbortSignal.timeout(1500),
    });
    if (res.ok) return "proxy";
  } catch {
    // Proxy unavailable; fall back to CLI cleanly
  }
  const root = getWorkspaceRoot();
  await execCli(cliPath, ["resume", "--path", root, "--clear-cooldown", provider, "--json"], root);
  return "cli";
}

async function markProviderCooldown(provider: string, duration: string): Promise<void> {
  const { cliPath } = getConfig();
  const root = getWorkspaceRoot();
  await execCli(cliPath, ["resume", "--path", root, "--cooldown", provider, "--for", duration, "--json"], root);
}

async function runPrepareResume(cooldownProvider?: string, duration?: string): Promise<ResumePayload> {
  const { cliPath } = getConfig();
  const root = getWorkspaceRoot();
  const args = ["resume", "--path", root, "--json"];
  if (cooldownProvider) {
    args.push("--cooldown", assertProviderName(cooldownProvider), "--for", assertDuration(duration ?? "5h"));
  }
  const payload = JSON.parse(await execCli(cliPath, args, root)) as ResumePayload;
  if (payload.has_context) {
    await vscode.env.clipboard.writeText(payload.brief);
  }
  await refreshStatus(false);
  return payload;
}

async function switchPreset(): Promise<void> {
  const current = lastFetched?.report.preset;
  const pick = await vscode.window.showQuickPick(
    PRESETS.map((p) => ({
      label: p,
      description: p === current ? "(current)" : "",
    })),
    { placeHolder: "Select ai-wrap routing preset" },
  );
  if (!pick) return;
  const updatedVia = await applyPreset(pick.label);
  await refreshStatus(true);
  void vscode.window.showInformationMessage(`ai-wrap preset set to '${pick.label}' (${updatedVia}).`);
}

async function handoffUpdate(): Promise<void> {
  const root = getWorkspaceRoot();
  if (!lastFetched?.report.handoff) {
    await refreshStatus(false);
    if (!lastFetched?.report.handoff) {
      await promptInitializeIfMissing(root);
      return;
    }
  }
  const { cliPath } = getConfig();
  await execCli(cliPath, ["handoff", "update", "--yes", "--path", root], root);
  await refreshStatus(true);
  void vscode.window.showInformationMessage("ai-wrap handoff updated.");
}

async function prepareResume(): Promise<void> {
  const root = getWorkspaceRoot();
  const payload = await runPrepareResume();
  if (!payload.has_context) {
    await promptInitializeIfMissing(root);
    return;
  }
  const shimsText =
    payload.refreshed_shims.length > 0 ? ` (synced ${payload.refreshed_shims.join(", ")})` : "";
  void vscode.window.showInformationMessage(`Copied cross-IDE resume brief to clipboard${shimsText}.`);
}

async function markCooldown(): Promise<void> {
  const picks = [
    ...SUB_PRESETS.map((s) => ({ label: s })),
    { label: "Custom...", description: "Enter a custom subscription or provider name" },
  ];
  const chosen = await vscode.window.showQuickPick(picks, {
    placeHolder: "Select subscription or provider hitting its limit",
  });
  if (!chosen) return;

  let provider = chosen.label;
  if (provider === "Custom...") {
    const custom = await vscode.window.showInputBox({
      prompt: "Enter subscription or provider name",
      placeHolder: "e.g. cline, antigravity, claude",
    });
    if (!custom || !custom.trim()) return;
    provider = custom.trim();
  }

  const dur = await vscode.window.showQuickPick(
    [
      ...DURATIONS.map((d) => ({ label: d })),
      { label: "Custom...", description: "Enter hours/minutes (e.g. 2h30m, 45m)" },
    ],
    { placeHolder: `Cooldown duration for '${provider}'` },
  );
  if (!dur) return;

  let durationValue = dur.label;
  if (durationValue === "Custom...") {
    const customDur = await vscode.window.showInputBox({
      prompt: "Enter cooldown duration (hours/minutes, e.g. 2h30m, 45m, 6h)",
      placeHolder: "2h30m",
      validateInput: (val) => (parseDurationMinutes(val) ? undefined : "Use e.g. 2h30m, 45m, or 6h (1m to 168h)."),
    });
    if (!customDur || !customDur.trim()) return;
    durationValue = assertDuration(customDur);
  }

  await markProviderCooldown(assertProviderName(provider), durationValue);
  await refreshStatus(true);
  void vscode.window.showInformationMessage(`Marked '${provider}' in cooldown for ${durationValue}.`);
}

async function clearCooldown(): Promise<void> {
  await refreshStatus(false);
  const report = lastFetched?.report;
  const active = report ? activeCooldownProviders(report) : [];
  if (active.length === 0) {
    void vscode.window.showInformationMessage("No active provider cooldowns.");
    return;
  }
  const provider =
    active.length === 1
      ? active[0]
      : await vscode.window.showQuickPick(active, { placeHolder: "Select provider cooldown to clear" });
  if (!provider) return;

  const clearedVia = await clearProviderCooldown(provider);
  await refreshStatus(true);
  void vscode.window.showInformationMessage(`Cleared cooldown for '${provider}' (${clearedVia}).`);
}

function assertProfileName(profile: string | undefined): string {
  if (!profile || !PROFILE_NAME_RE.test(profile)) {
    throw new Error("Invalid profile name (letters, digits, '_', '-' only).");
  }
  return profile;
}

function assertModelName(model: string | undefined, role: string): string {
  if (!model || !MODEL_NAME_RE.test(model)) {
    throw new Error(`Invalid ${role} model identifier.`);
  }
  return model;
}

async function dispatchDashboardAction(msg: DashboardMessage): Promise<string> {
  const root = getWorkspaceRoot();
  const { cliPath, proxyUrl } = getConfig();
  switch (msg.type) {
    case "refresh":
      return "Refreshed.";
    case "setPreset": {
      const via = await applyPreset(String(msg.preset ?? ""));
      return `Preset set to ${msg.preset} (${via}).`;
    }
    case "clearCooldown": {
      const provider = assertProviderName(msg.provider);
      const via = await clearProviderCooldown(provider);
      return `Cleared cooldown for ${provider} (${via}).`;
    }
    case "markCooldown": {
      const provider = assertProviderName(msg.provider);
      const duration = assertDuration(msg.duration);
      await markProviderCooldown(provider, duration);
      return `Marked ${provider} in cooldown for ${duration}.`;
    }
    case "prepareResume": {
      const payload = await runPrepareResume(undefined, undefined);
      if (!payload.has_context) return "No .ai-context/ in this workspace - initialize it first.";
      const shims = payload.refreshed_shims.length > 0 ? ` (synced ${payload.refreshed_shims.join(", ")})` : "";
      return `Copied cross-IDE resume brief${shims}.`;
    }
    case "setModels": {
      const args = ["models", "set", "--json", "--path", root];
      if (msg.profile !== undefined && msg.profile !== "") {
        args.push("--profile", assertProfileName(msg.profile.trim()));
      }
      let roleCount = 0;
      if (msg.router !== undefined && msg.router !== "") {
        args.push("--router", assertModelName(msg.router.trim(), "router"));
        roleCount += 1;
      }
      if (msg.coder !== undefined && msg.coder !== "") {
        args.push("--coder", assertModelName(msg.coder.trim(), "coder"));
        roleCount += 1;
      }
      if (msg.embed_model !== undefined && msg.embed_model !== "") {
        args.push("--embed", assertModelName(msg.embed_model.trim(), "embed_model"));
        roleCount += 1;
      }
      if (roleCount === 0) {
        throw new Error("At least one model selection change is required.");
      }
      const stdout = await execCli(cliPath, args, root);
      const parsed = JSON.parse(stdout) as { profile?: string; cache_notice?: string | null };
      const baseMsg = `Updated local models for profile ${parsed.profile ?? msg.profile ?? "active"}.`;
      return parsed.cache_notice ? `${baseMsg} ${parsed.cache_notice}` : baseMsg;
    }
    case "handoffUpdate":
      await execCli(cliPath, ["handoff", "update", "--yes", "--path", root], root);
      return "Handoff updated.";
    case "initWorkspace":
      await execCli(cliPath, ["init", "--path", root], root);
      await execCli(cliPath, ["sync-ide", "--path", root, "--target", "cline"], root);
      return "Initialized .ai-context/ and .clinerules/ai-wrap.md for Cline.";
    case "openProxyExternal":
      await vscode.env.openExternal(vscode.Uri.parse(`${proxyUrl}/dashboard`));
      return "";
    default:
      return "";
  }
}

async function onDashboardMessage(msg: DashboardMessage): Promise<void> {
  if (msg.type === "ready") {
    if (lastFetched) {
      postToDashboard({ type: "status", payload: lastFetched });
    } else {
      await refreshStatus(false);
    }
    return;
  }
  if (msg.type === "copyText") {
    await vscode.env.clipboard.writeText(String(msg.text ?? ""));
    postToDashboard({ type: "notice", message: "Copied to clipboard.", error: false, source: "action" });
    return;
  }
  if (msg.type === "probeModels") {
    const { cliPath } = getConfig();
    const root = getWorkspaceRoot();
    try {
      const stdout = await execCli(cliPath, ["models", "--json", "--path", root], root);
      const payload = JSON.parse(stdout) as unknown;
      postToDashboard({ type: "modelsInventory", payload });
    } catch (err) {
      const errMsg = err instanceof Error ? err.message : String(err);
      postToDashboard({ type: "notice", message: errMsg, error: true, source: "action" });
    }
    return;
  }
  let message = "";
  let isError = false;
  try {
    message = await dispatchDashboardAction(msg);
  } catch (err) {
    message = err instanceof Error ? err.message : String(err);
    isError = true;
  }
  postToDashboard({ type: "notice", message, error: isError, source: "action" });
  await refreshStatus(false);
}

async function openDashboard(): Promise<void> {
  if (dashboardPanel) {
    dashboardPanel.reveal(vscode.ViewColumn.Beside);
    await refreshStatus(false);
    return;
  }
  const panel = vscode.window.createWebviewPanel("aiWrapDashboard", "ai-wrap", vscode.ViewColumn.Beside, {
    enableScripts: true,
    retainContextWhenHidden: true,
    localResourceRoots: [],
  });
  dashboardPanel = panel;
  panel.webview.html = renderDashboardHtml(randomBytes(16).toString("hex"));
  panel.webview.onDidReceiveMessage((msg: DashboardMessage) => {
    void onDashboardMessage(msg);
  });
  panel.onDidDispose(() => {
    dashboardPanel = undefined;
  });
  await refreshStatus(false);
}

async function showMenu(): Promise<void> {
  const cooldowns = lastFetched ? activeCooldownProviders(lastFetched.report) : [];
  const items: Array<{ label: string; description: string; action: () => Promise<void> }> = [
    {
      label: "$(arrow-swap) Switch & Resume",
      description: "Sync .clinerules / shims & copy cross-IDE brief",
      action: prepareResume,
    },
    {
      label: "$(clock) Mark Subscription Cooldown",
      description: "Record 1h / 5h / 24h rate limit",
      action: markCooldown,
    },
    { label: "$(git-commit) Update Handoff", description: "ai-wrap handoff update --yes", action: handoffUpdate },
    {
      label: "$(settings-gear) Switch Routing Preset",
      description: `current: ${lastFetched?.report.preset ?? "unknown"}`,
      action: switchPreset,
    },
    {
      label: "$(dashboard) Open Dashboard",
      description: "interactive ai-wrap panel inside VS Code",
      action: openDashboard,
    },
    { label: "$(refresh) Refresh Status", description: "poll proxy or CLI now", action: () => refreshStatus(true) },
  ];
  if (cooldowns.length > 0) {
    items.splice(2, 0, {
      label: "$(clear-all) Clear Provider Cooldown",
      description: cooldowns.join(", "),
      action: clearCooldown,
    });
  }
  const selected = await vscode.window.showQuickPick(items, { placeHolder: "ai-wrap actions" });
  if (selected) {
    await selected.action();
  }
}

function resetPollingTimer(): void {
  if (refreshTimer) {
    clearInterval(refreshTimer);
    refreshTimer = undefined;
  }
  const { pollIntervalSeconds } = getConfig();
  refreshTimer = setInterval(() => {
    void refreshStatus(false);
  }, pollIntervalSeconds * 1000);
}

export function activate(context: vscode.ExtensionContext): void {
  statusBarItem = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 100);
  statusBarItem.command = "aiWrap.showMenu";
  statusBarItem.text = "$(pulse) ai-wrap";
  statusBarItem.show();

  context.subscriptions.push(
    statusBarItem,
    vscode.commands.registerCommand("aiWrap.showMenu", () => showMenu()),
    vscode.commands.registerCommand("aiWrap.resume", () => prepareResume()),
    vscode.commands.registerCommand("aiWrap.markCooldown", () => markCooldown()),
    vscode.commands.registerCommand("aiWrap.refresh", () => refreshStatus(true)),
    vscode.commands.registerCommand("aiWrap.switchPreset", () => switchPreset()),
    vscode.commands.registerCommand("aiWrap.handoffUpdate", () => handoffUpdate()),
    vscode.commands.registerCommand("aiWrap.clearCooldown", () => clearCooldown()),
    vscode.commands.registerCommand("aiWrap.openDashboard", () => openDashboard()),
    vscode.workspace.onDidChangeConfiguration((e) => {
      if (e.affectsConfiguration("aiWrap")) {
        resetPollingTimer();
        void refreshStatus(false);
      }
    }),
  );

  resetPollingTimer();
  void refreshStatus(false);
}

export function deactivate(): void {
  if (refreshTimer) {
    clearInterval(refreshTimer);
    refreshTimer = undefined;
  }
  dashboardPanel?.dispose();
  dashboardPanel = undefined;
  statusBarItem?.dispose();
  statusBarItem = undefined;
}
