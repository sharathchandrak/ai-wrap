import { execFile } from "node:child_process";
import * as vscode from "vscode";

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
  handoff: {
    objective: string;
    next_action: string;
    active_provider: string;
    stale_commits: number;
    last_verification?: LastVerification | null;
  } | null;
}

interface ResumePayload {
  root: string;
  has_context: boolean;
  refreshed_shims: string[];
  active_cooldowns: Array<{ provider: string; until: string; reason: string }>;
  warnings: string[];
  brief: string;
}

type StatusSource = "proxy" | "cli";

interface FetchedStatus {
  report: StatusReport;
  source: StatusSource;
}

const PRESETS = ["max_quality", "balanced", "quota_saver"] as const;
const SUB_PRESETS = ["cline", "antigravity", "claude", "cursor", "copilot", "local"] as const;
const DURATIONS = ["1h", "5h", "24h"] as const;

let statusBarItem: vscode.StatusBarItem | undefined;
let refreshTimer: ReturnType<typeof setInterval> | undefined;
let lastFetched: FetchedStatus | undefined;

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
        const msg = stderr?.trim() || err.message;
        reject(new Error(msg));
        return;
      }
      resolve(stdout);
    });
  });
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

function renderStatusBar(data: FetchedStatus): void {
  if (!statusBarItem) return;
  const { report, source } = data;
  const stale = report.handoff?.stale_commits ?? 0;
  const freshLabel = report.handoff ? (stale > 0 ? `stale ${stale}` : "fresh") : "uninit";
  const offloadPct = Math.round((report.roi?.offload_ratio ?? 0) * 100);
  const cooldowns = activeCooldownProviders(report);

  let text = `$(pulse) ai-wrap: ${report.preset} | ${freshLabel} | ${offloadPct}%`;
  if (cooldowns.length > 0) {
    text += ` | $(clock) ${cooldowns.length}`;
  }
  statusBarItem.text = text;
  statusBarItem.backgroundColor =
    stale > 0 || cooldowns.length > 0 ? new vscode.ThemeColor("statusBarItem.warningBackground") : undefined;

  const md = new vscode.MarkdownString(undefined, true);
  md.isTrusted = false;
  md.appendMarkdown(`**ai-wrap** \`v${report.version}\` *(source: ${source})*\n\n`);
  if (report.handoff) {
    md.appendMarkdown(`- **Objective:** ${report.handoff.objective || "_not set_"}\n`);
    md.appendMarkdown(`- **Next action:** ${report.handoff.next_action || "_not set_"}\n`);
    md.appendMarkdown(`- **Active provider:** \`${report.handoff.active_provider}\`\n`);
    md.appendMarkdown(`- **Stale commits:** ${stale}\n`);
    if (report.handoff.last_verification) {
      const v = report.handoff.last_verification;
      md.appendMarkdown(`- **Last Tier 0:** ${v.check} ${v.ok ? "PASS" : "FAIL"} (${v.duration_ms}ms)\n`);
    }
  } else {
    md.appendMarkdown("- `.ai-context/` not initialized in this workspace.\n");
  }
  const roi = report.roi;
  md.appendMarkdown(
    `- **ROI:** ${offloadPct}% offload · ${roi.local_tokens.toLocaleString()} local · ` +
      `${roi.compression_tokens.toLocaleString()} compress · ${roi.cache_hits} cache hits · ` +
      `$${roi.est_cost_saved_usd.toFixed(4)} saved\n`,
  );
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
  } catch (err) {
    statusBarItem.text = "$(warning) ai-wrap: offline";
    statusBarItem.backgroundColor = undefined;
    statusBarItem.tooltip = err instanceof Error ? err.message : String(err);
    if (showError) {
      void vscode.window.showErrorMessage(`ai-wrap status failed: ${err instanceof Error ? err.message : String(err)}`);
    }
  }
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

  const { cliPath, proxyUrl } = getConfig();
  let updatedVia = "";
  try {
    const res = await fetch(`${proxyUrl}/api/preset`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ preset: pick.label }),
      signal: AbortSignal.timeout(1500),
    });
    if (res.ok) updatedVia = "proxy";
  } catch {
    // Fall back to CLI
  }
  if (!updatedVia) {
    await execCli(cliPath, ["preset", pick.label], getWorkspaceRoot());
    updatedVia = "cli";
  }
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
  const { cliPath } = getConfig();
  const root = getWorkspaceRoot();
  const stdout = await execCli(cliPath, ["resume", "--path", root, "--json"], root);
  const payload = JSON.parse(stdout) as ResumePayload;
  if (!payload.has_context) {
    await promptInitializeIfMissing(root);
    return;
  }
  await vscode.env.clipboard.writeText(payload.brief);
  await refreshStatus(true);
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
    DURATIONS.map((d) => ({ label: d })),
    { placeHolder: `Cooldown duration for '${provider}'` },
  );
  if (!dur) return;

  const { cliPath } = getConfig();
  const root = getWorkspaceRoot();
  await execCli(cliPath, ["resume", "--path", root, "--cooldown", provider, "--for", dur.label, "--json"], root);
  await refreshStatus(true);
  void vscode.window.showInformationMessage(`Marked '${provider}' in cooldown for ${dur.label}.`);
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

  const { cliPath, proxyUrl } = getConfig();
  let clearedVia = "";
  try {
    const res = await fetch(`${proxyUrl}/api/cooldowns/${encodeURIComponent(provider)}/clear`, {
      method: "POST",
      signal: AbortSignal.timeout(1500),
    });
    if (res.ok) clearedVia = "proxy";
  } catch {
    // Proxy unavailable; fall back to CLI cleanly
  }
  if (!clearedVia) {
    const root = getWorkspaceRoot();
    await execCli(cliPath, ["resume", "--path", root, "--clear-cooldown", provider, "--json"], root);
    clearedVia = "cli";
  }
  await refreshStatus(true);
  void vscode.window.showInformationMessage(`Cleared cooldown for '${provider}' (${clearedVia}).`);
}

async function openDashboard(): Promise<void> {
  const { proxyUrl } = getConfig();
  await vscode.env.openExternal(vscode.Uri.parse(`${proxyUrl}/dashboard`));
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
    { label: "$(browser) Open Local Dashboard", description: `${getConfig().proxyUrl}/dashboard`, action: openDashboard },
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
  statusBarItem?.dispose();
  statusBarItem = undefined;
}
