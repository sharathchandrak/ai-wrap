import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
  type McpUiHostContext,
} from "@modelcontextprotocol/ext-apps";

interface ProviderStatus {
  model: string;
  cooldown_until: string | null;
  usage_ratio: number;
  caps: { hourly_requests: number; hourly_tokens: number };
  window?: { requests: number; tokens: number };
}

interface DailyRow {
  day: string;
  local_tokens: number;
  cloud_tokens: number;
  compression_tokens: number;
  cache_hits: number;
  cache_tokens_saved: number;
  tier0_runs: number;
}

interface RecentRequest {
  ts: string;
  provider: string;
  model: string;
  tier: string;
  route_reason: string;
  status: number;
  failover_from: string | null;
  prompt_tokens: number;
  completion_tokens: number;
  latency_ms: number;
}

interface RecentCompression {
  ts: string;
  kind: string;
  model: string;
  status: string;
  prompt_tokens: number;
  eval_tokens: number;
  total_ms: number;
  mode?: string;
  fidelity_status?: string;
  raw_est_tokens?: number;
  emitted_est_tokens?: number;
  net_tokens_saved?: number;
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

interface HookReceipt {
  session_start?: HookSessionStartReceipt | null;
}

interface WorkingSetItem {
  path: string;
  purpose?: string;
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

interface HandoffInfo {
  objective: string;
  next_action: string;
  active_provider: string;
  stale_commits: number;
  branch?: string;
  head_sha?: string;
  guardrails?: string[];
  known_issues?: string[];
  active_working_set?: WorkingSetItem[];
  last_verification?: LastVerification | null;
  hook_receipt?: HookReceipt | null;
  warm_context?: WarmContextSummary | null;
}

interface RoiInfo {
  local_tokens: number;
  cloud_tokens: number;
  offload_ratio: number;
  compression_tokens: number;
  cache_hits: number;
  cache_tokens_saved: number;
  est_cost_saved_usd: number;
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

interface OffloadRepoInfo {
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
}

interface OffloadGlobalInfo {
  cloud_tracked: boolean;
  cloud_24h_tokens: number;
  cloud_24h_requests: number;
  cloud_24h_cost_usd: number;
  cloud_sources: string[];
}

interface OffloadInfo {
  repo: OffloadRepoInfo;
  global: OffloadGlobalInfo;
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

interface ModelSuggestion {
  tag: string;
  est_size_gb: number;
  score: number;
  note: string;
  installed: boolean;
  pull_command: string;
}

interface ModelsInventory {
  active_profile: string;
  profile_source: string;
  ollama_base_url: string;
  backend?: "ollama" | "openai_compat" | "none";
  base_url?: string;
  embed_backend?: string;
  embed_base_url?: string;
  embed_reachable?: boolean | null;
  embed_error?: string | null;
  capabilities?: BackendCapabilities;
  reachable: boolean;
  error: string | null;
  configured: {
    router: string;
    coder: string;
    heavy: string;
    embed_model: string;
  };
  installed: string[];
  chat_models: string[];
  embed_models: string[];
  loaded: string[];
  suggestions: Record<"router" | "coder" | "embed_model", ModelSuggestion[]>;
}

interface ModelSwitchResult {
  profile: string;
  updated: Record<string, string>;
  models: { router: string; coder: string; heavy: string; embed_model: string };
  cache_partition_changed?: boolean;
  cache_notice?: string | null;
}

interface UsageSummary {
  totals_24h: { requests: number; total_tokens: number; est_cost_usd: number; sources?: string[] };
  runaway_alerts: number;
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

interface ContextBudgetSummary {
  total_tokens: number;
  window_tokens: number;
  utilization_pct: number;
  warning_count: number;
  warnings?: string[];
  warning_details?: ContextWarningDetail[];
  largest_items?: ContextBudgetItem[];
}

interface SetupInfo {
  shell_guard: boolean;
}

interface StatusReport {
  version: string;
  preset: string;
  failover_threshold: number;
  providers: Record<string, ProviderStatus>;
  roi: RoiInfo;
  offload?: OffloadInfo;
  models?: ModelsSummary;
  proxy?: { has_cloud_providers?: boolean };
  setup?: SetupInfo;
  daily_savings: DailyRow[];
  recent: { requests: RecentRequest[]; compressions: RecentCompression[] };
  handoff: HandoffInfo | null;
  usage_summary?: UsageSummary;
  context_budget?: ContextBudgetSummary;
  resume_brief?: string;
  refreshed_shims?: string[];
  model_switch?: ModelSwitchResult;
}

interface DirtyModelsDraft {
  router: string;
  coder: string;
  embed_model: string;
}

const PRESETS = ["max_quality", "balanced", "quota_saver"] as const;
const SUB_PRESETS = ["antigravity", "cline", "claude", "cursor", "codex", "copilot", "local"] as const;
const DURATIONS: ReadonlyArray<readonly [number, string]> = [
  [60, "1h"],
  [300, "5h"],
  [1440, "24h"],
];
const PICKER_ROLES: ReadonlyArray<readonly ["router" | "coder" | "embed_model", string]> = [
  ["router", "Router / Fast"],
  ["coder", "Coder / Compress"],
  ["embed_model", "Embedding Model"],
];

const app = new App({ name: "ai-wrap-status", version: "1.3.0" });

let currentReport: StatusReport | null = null;
let modelsInventory: ModelsInventory | null = null;
let dirtyModelsDraft: DirtyModelsDraft | null = null;
let userToggledPreset = false;
let lastAutoPresetOpen: boolean | null = null;
let busy = false;
let busyActionToken = 0;
let receivedInitialResult = false;
let selectedDurationMins = 300;
let useCustomDuration = false;
let userPickedProvider = false;
let currentHookFresh = false;
let handoffDetailsOpen = false;
let contextDetailsOpen: boolean | null = null;
let pendingHandoffSummary = "";
let hostCanUpdateContext = false;
let hostCanSendMessage = false;
let handoffAttachedToChat = false;

function el<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  opts?: { className?: string; text?: string },
  children?: (HTMLElement | Text)[],
): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  if (opts?.className) node.className = opts.className;
  if (opts?.text !== undefined) node.textContent = opts.text;
  if (children) {
    for (const child of children) node.appendChild(child);
  }
  return node;
}

function setBanner(message: string, isError = false): void {
  const banner = document.getElementById("banner");
  if (!banner) return;
  if (!message) {
    banner.textContent = "";
    banner.className = "banner";
    return;
  }
  banner.textContent = message;
  banner.className = isError ? "banner visible error" : "banner visible";
}

function setResumeStatus(message: string, isError = false): void {
  const elNode = document.getElementById("resume-status");
  if (!elNode) return;
  elNode.textContent = message;
  elNode.style.color = isError ? "var(--err)" : "";
}

function resolveCapabilities(summary?: ModelsSummary, inv?: ModelsInventory | null): BackendCapabilities {
  const raw = inv?.capabilities ?? summary?.capabilities;
  const backend = raw?.backend ?? inv?.backend ?? summary?.backend ?? "ollama";
  return {
    backend,
    can_pull: raw?.can_pull ?? backend === "ollama",
    can_inspect_loaded: raw?.can_inspect_loaded ?? backend === "ollama",
    can_switch_model: raw?.can_switch_model ?? backend !== "none",
    can_switch_embed: raw?.can_switch_embed ?? backend !== "none",
    can_embed: raw?.can_embed ?? true,
  };
}

function hasEditableModels(caps: BackendCapabilities): boolean {
  return caps.can_switch_model || (caps.can_switch_embed && caps.can_embed);
}

function hasPendingModelChanges(): boolean {
  if (!dirtyModelsDraft) return false;
  const base = currentReport?.models ?? modelsInventory?.configured;
  if (!base) return false;
  const caps = resolveCapabilities(currentReport?.models, modelsInventory);
  const chatDirty = caps.can_switch_model && (dirtyModelsDraft.router !== base.router || dirtyModelsDraft.coder !== base.coder);
  const embedDirty = caps.can_switch_embed && caps.can_embed && dirtyModelsDraft.embed_model !== base.embed_model;
  return chatDirty || embedDirty;
}

function syncWorkspaceButtons(): void {
  const hasHandoff = Boolean(currentReport?.handoff);
  const caps = resolveCapabilities(currentReport?.models, modelsInventory);
  const sendBtn = document.getElementById("send-handoff-btn") as HTMLButtonElement | null;
  if (sendBtn) {
    sendBtn.disabled = busy || !hasHandoff;
    sendBtn.title = hasHandoff
      ? "Review, edit, and attach handoff to your next chat message"
      : "Run ai-wrap init in this workspace first";
  }
  const hasDraft = Boolean(pendingHandoffSummary.trim());
  for (const id of ["attach-handoff-btn", "confirm-send-handoff-btn", "copy-handoff-btn"]) {
    const btn = document.getElementById(id) as HTMLButtonElement | null;
    if (btn) btn.disabled = busy || !hasDraft;
  }
  const clearAttachedBtn = document.getElementById("clear-attached-handoff-btn") as HTMLButtonElement | null;
  if (clearAttachedBtn) {
    clearAttachedBtn.classList.toggle("hidden", !(handoffAttachedToChat && hostCanUpdateContext));
    clearAttachedBtn.disabled = busy;
  }
  const prepBtn = document.getElementById("prepare-resume-btn") as HTMLButtonElement | null;
  if (prepBtn) {
    prepBtn.disabled = busy || !hasHandoff;
    prepBtn.title = hasHandoff
      ? "Refresh handoff & active IDE shims and copy resume brief"
      : "Run ai-wrap init in this workspace first";
  }
  const scanBtn = document.getElementById("scan-models-btn") as HTMLButtonElement | null;
  if (scanBtn) {
    scanBtn.disabled = busy || (caps.backend === "none" && !caps.can_embed);
  }
  const saveModelsBtn = document.getElementById("save-models-btn") as HTMLButtonElement | null;
  if (saveModelsBtn) {
    saveModelsBtn.disabled = busy || !hasEditableModels(caps) || !hasPendingModelChanges();
  }
}

function setBusy(nextBusy: boolean): void {
  busy = nextBusy;
  for (const control of document.querySelectorAll("button, input")) {
    (control as HTMLButtonElement | HTMLInputElement).disabled = nextBusy;
  }
  syncWorkspaceButtons();
}

function beginBusy(): number {
  busyActionToken += 1;
  setBusy(true);
  return busyActionToken;
}

function endBusy(token: number): void {
  if (token === busyActionToken) {
    setBusy(false);
  }
}

function isStatusReportLike(obj: unknown): obj is StatusReport {
  if (!obj || typeof obj !== "object") return false;
  const rec = obj as Record<string, unknown>;
  return typeof rec.preset === "string" && ("offload" in rec || "roi" in rec || "handoff" in rec);
}

function extractReport(
  result: { structuredContent?: unknown; content?: Array<{ type?: string; text?: string }> } | null | undefined,
): StatusReport | null {
  if (!result || typeof result !== "object") return null;
  if (isStatusReportLike(result.structuredContent)) {
    return result.structuredContent;
  }
  const textBlock = result.content?.find((c) => c.type === "text" && typeof c.text === "string");
  if (!textBlock?.text) return null;
  try {
    const parsed = JSON.parse(textBlock.text) as unknown;
    if (isStatusReportLike(parsed)) {
      return parsed;
    }
  } catch {
    // Non-JSON text summary is expected when structuredContent is missing
  }
  return null;
}

function formatAge(tsMs: number): string {
  const diffSecs = Math.max(0, Math.floor((Date.now() - tsMs) / 1000));
  if (diffSecs < 60) return `${diffSecs}s ago`;
  const mins = Math.floor(diffSecs / 60);
  if (mins < 60) return `${mins}m ago`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) return `${hours}h ago`;
  return `${Math.floor(hours / 24)}d ago`;
}

function renderPresets(report: StatusReport): void {
  const details = document.getElementById("preset-details") as HTMLDetailsElement | null;
  const summary = document.getElementById("preset-summary");
  const localProxy = report.offload?.repo.local_proxy_tokens ?? report.roi?.local_tokens ?? 0;
  const cloudProxy = report.offload?.repo.cloud_proxy_tokens ?? report.roi?.cloud_tokens ?? 0;
  const hasCloud = Boolean(report.proxy?.has_cloud_providers);
  const proxyActive = hasCloud || localProxy > 0 || cloudProxy > 0;
  if (summary) {
    summary.textContent = proxyActive
      ? `Proxy Routing Preset (${report.preset})`
      : `Proxy Routing Preset (${report.preset} — inactive when ai-wrap serve is off)`;
  }
  if (details && !userToggledPreset && details.open !== proxyActive) {
    lastAutoPresetOpen = proxyActive;
    details.open = proxyActive;
  }

  const container = document.getElementById("preset-buttons");
  if (!container) return;
  container.replaceChildren();
  for (const preset of PRESETS) {
    const btn = el("button", {
      className: preset === report.preset ? "active" : "",
      text: preset,
    });
    btn.type = "button";
    btn.disabled = busy;
    btn.addEventListener("click", () => {
      void runMutation("app_set_preset", { preset }, `Switched routing preset to ${preset}.`);
    });
    container.appendChild(btn);
  }
}

function renderHookReceipt(handoff: HandoffInfo | null, setup?: SetupInfo): void {
  const badgeEl = document.getElementById("hook-receipt-badge");
  if (!badgeEl) return;
  badgeEl.replaceChildren();
  badgeEl.className = "badge-row";
  currentHookFresh = false;
  const ss = handoff?.hook_receipt?.session_start;
  if (ss && typeof ss.ts === "string") {
    const tsMs = Date.parse(ss.ts);
    if (Number.isFinite(tsMs)) {
      const ageText = formatAge(tsMs);
      const chars = typeof ss.injected_chars === "number" ? ss.injected_chars : 0;
      const fmt = typeof ss.format === "string" && ss.format ? ss.format : "hook";
      const trunc = ss.truncated === true ? " · truncated" : "";
      const ageMs = Date.now() - tsMs;
      currentHookFresh = ageMs >= 0 && ageMs < 30 * 60 * 1000 && (handoff?.stale_commits ?? 0) === 0;
      badgeEl.appendChild(
        el("span", {
          className: currentHookFresh ? "badge ok" : "badge",
          text: `Startup hook: ${fmt} (${chars} chars · ${ageText}${trunc})`,
        }),
      );
    }
  }
  if (setup !== undefined) {
    badgeEl.appendChild(
      el("span", {
        className: setup.shell_guard ? "badge ok" : "badge",
        text: `Shell guard: ${setup.shell_guard ? "on" : "off"}`,
      }),
    );
  }
  const warm = handoff?.warm_context;
  if (warm) {
    if (!warm.exists) {
      badgeEl.appendChild(el("span", { className: "badge", text: "Warm: none" }));
    } else {
      const counts = `${warm.hot_symbols_count} sym · ${warm.hot_symbols_chars}c · ${warm.cached_qa_topics_count} Q&A`;
      const reason = warm.stale ? `${warm.head_match === false ? "head drift" : "dirty drift"} · ` : "";
      badgeEl.appendChild(
        el("span", {
          className: warm.stale ? "badge warn" : "badge ok",
          text: `Warm: ${warm.stale ? "stale" : "fresh"} (${reason}${counts})`,
        }),
      );
    }
  }
}

function renderHandoff(handoff: HandoffInfo | null, setup?: SetupInfo): void {
  const container = document.getElementById("handoff-panel");
  if (!container) return;
  container.replaceChildren();
  renderHookReceipt(handoff, setup);
  syncWorkspaceButtons();
  if (!handoff) {
    container.className = "muted";
    container.textContent = "No .ai-context/ initialized in this workspace.";
    return;
  }
  container.className = "";
  const badgeClass = handoff.stale_commits > 0 ? "badge warn" : "badge ok";
  const badgeText = handoff.stale_commits > 0 ? `stale (${handoff.stale_commits} commits)` : "fresh";
  const topChildren: (HTMLElement | Text)[] = [
    el("span", { className: badgeClass, text: badgeText }),
    document.createTextNode("  active: "),
    el("span", { className: "mono", text: handoff.active_provider || "none" }),
  ];
  const branchHead = [handoff.branch, handoff.head_sha].filter(Boolean).join(" @ ");
  if (branchHead) {
    topChildren.push(el("span", { className: "muted mono", text: ` · ${branchHead}` }));
  }
  container.appendChild(el("div", { className: "kv" }, topChildren));
  container.appendChild(
    el("div", { className: "kv" }, [
      el("strong", { text: "Objective: " }),
      document.createTextNode(handoff.objective || "(not set)"),
    ]),
  );
  container.appendChild(
    el("div", { className: "kv" }, [
      el("strong", { text: "Next: " }),
      document.createTextNode(handoff.next_action || "(not set)"),
    ]),
  );
  if (handoff.last_verification) {
    const v = handoff.last_verification;
    container.appendChild(
      el("div", { className: "kv" }, [
        el("strong", { text: "Verify: " }),
        el("span", {
          className: v.ok ? "badge ok" : "badge err",
          text: `${v.check} ${v.ok ? "PASS" : "FAIL"} (${v.duration_ms}ms)`,
        }),
      ]),
    );
  }
  const guardrails = handoff.guardrails ?? [];
  const workingSet = handoff.active_working_set ?? [];
  const issues = handoff.known_issues ?? [];
  if (guardrails.length || workingSet.length || issues.length) {
    const details = el("details", { className: "handoff-details" });
    details.open = handoffDetailsOpen;
    details.addEventListener("toggle", () => {
      handoffDetailsOpen = details.open;
    });
    details.appendChild(
      el("summary", {
        text: `Guardrails (${guardrails.length}) · Working set (${workingSet.length}) · Issues (${issues.length})`,
      }),
    );
    const body = el("div", { className: "handoff-details-body" });
    if (guardrails.length) {
      body.appendChild(el("div", { className: "handoff-sub-title", text: "Guardrails" }));
      body.appendChild(
        el(
          "ul",
          { className: "handoff-list" },
          guardrails.map((g) => el("li", { text: g })),
        ),
      );
    }
    if (workingSet.length) {
      body.appendChild(el("div", { className: "handoff-sub-title", text: "Active working set" }));
      body.appendChild(
        el(
          "ul",
          { className: "handoff-list" },
          workingSet.map((w) => {
            const kids: (HTMLElement | Text)[] = [el("span", { className: "mono", text: w.path })];
            if (w.purpose) kids.push(document.createTextNode(` — ${w.purpose}`));
            return el("li", undefined, kids);
          }),
        ),
      );
    }
    if (issues.length) {
      body.appendChild(el("div", { className: "handoff-sub-title", text: "Known issues" }));
      body.appendChild(
        el(
          "ul",
          { className: "handoff-list" },
          issues.map((i) => el("li", { text: i })),
        ),
      );
    }
    details.appendChild(body);
    container.appendChild(details);
  }
}

function renderSavings(report: StatusReport): void {
  const container = document.getElementById("roi-panel");
  if (!container) return;
  container.replaceChildren();

  const repo = report.offload?.repo;
  const globalUsage = report.offload?.global;
  const roi = report.roi;

  const keptTokens = repo
    ? repo.tokens_kept_out_of_cloud
    : (roi.local_tokens || 0) + (roi.compression_tokens || 0) + (roi.cache_tokens_saved || 0);
  const tier0Runs = repo ? repo.tier0_runs : 0;
  const cacheHits = repo ? repo.cache_hits : (roi.cache_hits || 0);
  const cacheSaved = repo ? repo.cache_tokens_saved : (roi.cache_tokens_saved || 0);
  const localCompute = repo ? repo.compression_local_compute_tokens : (roi.compression_tokens || 0);
  const proxyRatio = repo ? repo.proxy_offload_ratio : null;

  const repoItems: Array<[string, string, string?]> = [
    ["Tokens Kept Out of Cloud", keptTokens.toLocaleString()],
    ["Local Checks Run", String(tier0Runs)],
    ["Q&A Cache Hits", String(cacheHits), `${cacheSaved.toLocaleString()}t saved`],
  ];
  if (proxyRatio !== null && proxyRatio !== undefined) {
    repoItems.push(["Proxy Local Ratio", `${Math.round(proxyRatio * 100)}%`]);
  }
  if (report.context_budget) {
    const warn = report.context_budget.warning_count > 0 ? ` · ${report.context_budget.warning_count}w` : "";
    repoItems.push([
      "Context",
      `${report.context_budget.total_tokens.toLocaleString()}t`,
      `${report.context_budget.utilization_pct}%${warn}`,
    ]);
  }

  const repoGrid = el("div", { className: "kpis" });
  for (const [label, value, sub] of repoItems) {
    const children = [
      el("div", { className: "kpi-label", text: label }),
      el("div", { className: "kpi-value", text: value }),
    ];
    if (sub) children.push(el("div", { className: "kpi-sub", text: sub }));
    repoGrid.appendChild(el("div", { className: "kpi" }, children));
  }

  const computeSuffix =
    keptTokens < localCompute && (repo?.compression_net_tokens_saved ?? 0) === 0 && localCompute > 0
      ? " · includes pre-v0.9 legacy runs"
      : "";
  const repoChildren: HTMLElement[] = [
    el("div", { className: "scope-title", text: "This Repo · All-Time" }),
    repoGrid,
  ];
  const byKind = repo?.compression_by_kind;
  if (byKind) {
    const kindOrder = ["shell", "tier0", "diff", "log"];
    const extraKinds = Object.keys(byKind).filter((k) => !kindOrder.includes(k));
    const kindRow = el("div", { className: "kind-row" });
    for (const kind of [...kindOrder, ...extraKinds]) {
      const stats = byKind[kind];
      if (!stats) continue;
      kindRow.appendChild(
        el("span", {
          className: stats.runs > 0 ? "badge ok mono" : "badge mono",
          text: `${kind}: ${stats.net_tokens_saved.toLocaleString()}t (${stats.runs})`,
        }),
      );
    }
    if (kindRow.childElementCount > 0) repoChildren.push(kindRow);
  }
  const cacheSummary = repo?.cache;
  if (cacheSummary) {
    const cacheLine = el("div", {
      className: "muted mono",
      text: `Q&A cache: ${cacheSummary.fresh_entries} fresh · ${cacheSummary.scoped_entries} file-scoped · ${cacheSummary.stale_entries} stale (${cacheSummary.entries} total)`,
    });
    cacheLine.style.marginTop = "6px";
    repoChildren.push(cacheLine);
  }
  const computeLine = el("div", {
    className: "muted",
    text: `Local model compute: ${localCompute.toLocaleString()} tok (on-device, $0)${computeSuffix}`,
  });
  computeLine.style.marginTop = "6px";
  repoChildren.push(computeLine);

  const ctx = report.context_budget;
  if (ctx) {
    const details = ctx.warning_details ?? [];
    const fallbackMsgs = ctx.warnings ?? [];
    const largest = ctx.largest_items ?? [];
    if (details.length || fallbackMsgs.length || largest.length) {
      const warnCount = details.length || fallbackMsgs.length;
      const targets = Array.from(new Set(details.map((d) => d.target).filter(Boolean)));
      const ctxDetails = el("details", { className: "handoff-details" });
      ctxDetails.id = "context-budget-details";
      ctxDetails.open = contextDetailsOpen ?? warnCount > 0;
      ctxDetails.addEventListener("toggle", () => {
        contextDetailsOpen = ctxDetails.open;
      });
      const summaryText =
        warnCount > 0
          ? `Context warnings (${warnCount})${targets.length ? `: ${targets.join(", ")}` : ""}`
          : `Context footprint (top ${largest.length} items)`;
      ctxDetails.appendChild(el("summary", { text: summaryText }));
      const body = el("div", { className: "handoff-details-body" });
      if (warnCount > 0) {
        body.appendChild(el("div", { className: "handoff-sub-title", text: "Warnings" }));
        const ul = el("ul", { className: "handoff-list" });
        if (details.length) {
          for (const d of details) {
            const kids: (HTMLElement | Text)[] = [];
            if (d.target && !d.message.includes(d.target)) {
              kids.push(el("span", { className: "mono", text: `[${d.target}] ` }));
            }
            kids.push(document.createTextNode(d.message));
            ul.appendChild(el("li", undefined, kids));
          }
        } else {
          for (const msg of fallbackMsgs) {
            ul.appendChild(el("li", { text: msg }));
          }
        }
        body.appendChild(ul);
      }
      if (largest.length) {
        body.appendChild(el("div", { className: "handoff-sub-title", text: "Largest context items" }));
        body.appendChild(
          el(
            "ul",
            { className: "handoff-list" },
            largest.map((item) =>
              el("li", undefined, [
                el("span", { className: "mono", text: item.name }),
                document.createTextNode(` — ${item.tokens.toLocaleString()} tok`),
              ]),
            ),
          ),
        );
      }
      ctxDetails.appendChild(body);
      repoChildren.push(ctxDetails);
    }
  }

  const repoBlock = el("div", { className: "scope-block" }, repoChildren);

  const cloudTracked = globalUsage
    ? globalUsage.cloud_tracked
    : Boolean((report.usage_summary?.totals_24h.total_tokens ?? 0) > 0);
  const cloudTokens = globalUsage
    ? globalUsage.cloud_24h_tokens
    : (report.usage_summary?.totals_24h.total_tokens ?? 0);
  const cloudCost = globalUsage
    ? globalUsage.cloud_24h_cost_usd
    : (report.usage_summary?.totals_24h.est_cost_usd ?? 0);
  const cloudSources = globalUsage?.cloud_sources ?? report.usage_summary?.totals_24h.sources ?? [];
  const sourceText = cloudSources.length ? ` (${cloudSources.join(", ")})` : "";
  const cloudText = cloudTracked
    ? `${cloudTokens.toLocaleString()} tok | $${cloudCost.toFixed(4)}${sourceText}`
    : "Not tracked (IDE subscription)";

  const globalBlock = el("div", { className: "scope-block" }, [
    el("div", { className: "scope-title", text: "All Repos · 24h" }),
    el("div", { className: "kpi" }, [
      el("div", { className: "kpi-label", text: "Tracked Cloud Usage" }),
      el("div", { className: "mono", text: cloudText }),
    ]),
  ]);

  container.append(repoBlock, globalBlock);
}

function buildRoleChoices(
  role: "router" | "coder" | "embed_model",
  inventory: ModelsInventory,
  activeTag: string,
): string[] {
  const seen = new Set<string>();
  const ordered: string[] = [];
  const pushTag = (tag: string | undefined): void => {
    const clean = (tag ?? "").trim();
    if (!clean || seen.has(clean)) return;
    seen.add(clean);
    ordered.push(clean);
  };
  pushTag(activeTag);
  pushTag(inventory.configured[role]);
  const pool = role === "embed_model" ? inventory.embed_models : inventory.chat_models;
  for (const tag of pool) pushTag(tag);
  for (const item of inventory.suggestions[role] ?? []) {
    if (item.installed) pushTag(item.tag);
  }
  return ordered;
}

function renderModels(summary?: ModelsSummary): void {
  const summaryEl = document.getElementById("models-summary");
  const scanStatusEl = document.getElementById("models-scan-status");
  const pickerEl = document.getElementById("models-picker-area");
  const saveBtn = document.getElementById("save-models-btn");
  if (!summaryEl || !pickerEl || !scanStatusEl) return;

  summaryEl.replaceChildren();
  const active: ModelsSummary | undefined =
    summary ??
    (modelsInventory
      ? {
          ...modelsInventory.configured,
          active_profile: modelsInventory.active_profile,
          profile_source: modelsInventory.profile_source,
          ollama_base_url: modelsInventory.ollama_base_url,
          backend: modelsInventory.backend,
          base_url: modelsInventory.base_url,
          embed_backend: modelsInventory.embed_backend,
          embed_base_url: modelsInventory.embed_base_url,
          capabilities: modelsInventory.capabilities,
        }
      : undefined);
  const caps = resolveCapabilities(active, modelsInventory);
  const activeUrl = (active?.base_url ?? active?.ollama_base_url ?? "") || "(disabled)";
  const embedBackend = active?.embed_backend ?? (caps.can_embed ? caps.backend : "disabled");
  const embedUrl = active?.embed_base_url ?? "";

  if (!active) {
    summaryEl.className = "muted";
    summaryEl.textContent = "Model configuration unavailable.";
  } else {
    summaryEl.className = "";
    summaryEl.appendChild(
      el("div", { className: "kv" }, [
        el("strong", { text: "Profile: " }),
        el("span", { className: "mono", text: `${active.active_profile} (${active.profile_source})` }),
        document.createTextNode("  "),
        el("span", { className: caps.backend === "none" ? "badge" : "badge ok", text: caps.backend }),
        document.createTextNode("  "),
        el("span", { className: "mono muted", text: activeUrl }),
      ]),
    );
    summaryEl.appendChild(
      el("div", { className: "kv mono" }, [
        document.createTextNode(`router=${active.router}  coder=${active.coder}  embed=${active.embed_model}`),
      ]),
    );
    summaryEl.appendChild(
      el("div", {
        className: "muted mono",
        text: caps.can_embed
          ? `Embeddings: ${embedBackend}${embedUrl ? ` (${embedUrl})` : ""}`
          : "Embeddings: disabled (exact cache only)",
      }),
    );
    if (active.heavy) {
      summaryEl.appendChild(
        el("div", {
          className: "muted mono",
          text: `heavy=${active.heavy} (CLI/TOML only)`,
        }),
      );
    }
  }

  scanStatusEl.replaceChildren();
  pickerEl.replaceChildren();
  if (!modelsInventory) {
    saveBtn?.classList.add("hidden");
    syncWorkspaceButtons();
    return;
  }

  saveBtn?.classList.toggle("hidden", !hasEditableModels(caps));
  if (!dirtyModelsDraft) {
    dirtyModelsDraft = {
      router: active?.router ?? modelsInventory.configured.router,
      coder: active?.coder ?? modelsInventory.configured.coder,
      embed_model: active?.embed_model ?? modelsInventory.configured.embed_model,
    };
  }

  const loadedText =
    caps.can_inspect_loaded && modelsInventory.loaded.length ? ` · loaded: ${modelsInventory.loaded.join(", ")}` : "";
  if (caps.backend === "none") {
    scanStatusEl.textContent = caps.can_embed
      ? "Deterministic-only chat (split embeddings active)"
      : "Deterministic-only mode (no local LLM)";
  } else if (modelsInventory.reachable) {
    scanStatusEl.textContent = `${caps.backend} reachable (${modelsInventory.installed.length} installed${loadedText})`;
  } else {
    scanStatusEl.textContent = `${caps.backend} offline (${modelsInventory.error ?? "unreachable"})${
      caps.can_pull ? " — showing configured & pull commands" : ""
    }`;
  }

  for (const [role, label] of PICKER_ROLES) {
    const selectedTag = dirtyModelsDraft[role];
    const isEmbed = role === "embed_model";
    const canEditRole = isEmbed ? caps.can_switch_embed && caps.can_embed : caps.can_switch_model;
    const roleChildren: (HTMLElement | Text)[] = [el("div", { className: "sub-title", text: label })];

    if (!canEditRole) {
      const note =
        isEmbed && !caps.can_embed
          ? "Embeddings: disabled (exact cache only)"
          : caps.backend === "none" && !isEmbed
            ? `${selectedTag} — disabled (backend=none)`
            : `${selectedTag} — Server-pinned ${isEmbed ? "embed" : "chat"} model — switch on server or edit [profiles.*] via CLI`;
      roleChildren.push(el("div", { className: "muted mono", text: note }));
      pickerEl.appendChild(el("div", { className: "model-role" }, roleChildren));
      continue;
    }

    const choices = buildRoleChoices(role, modelsInventory, selectedTag);
    const chipsWrap = el("div", { className: "model-chips" });
    for (const tag of choices) {
      const chip = el("button", {
        className: tag === selectedTag ? "model-chip active" : "model-chip",
        text: tag,
      });
      chip.type = "button";
      chip.disabled = busy;
      chip.addEventListener("click", () => {
        if (!dirtyModelsDraft) return;
        dirtyModelsDraft[role] = tag;
        renderModels(currentReport?.models);
      });
      chipsWrap.appendChild(chip);
    }
    roleChildren.push(chipsWrap);

    if (caps.can_pull) {
      const missing = (modelsInventory.suggestions[role] ?? []).filter((item) => !item.installed);
      if (missing.length) {
        const pullRow = el("div", { className: "pull-row" });
        for (const sug of missing.slice(0, 2)) {
          const pullBtn = el("button", {
            className: "chip mono",
            text: `Copy: ${sug.pull_command}`,
          });
          pullBtn.type = "button";
          pullBtn.disabled = busy;
          pullBtn.addEventListener("click", () => {
            void tryCopyText(sug.pull_command).then((copied) => {
              setBanner(copied ? `Copied '${sug.pull_command}'.` : `Run in terminal: ${sug.pull_command}`);
            });
          });
          pullRow.appendChild(pullBtn);
        }
        roleChildren.push(pullRow);
      }
    }

    pickerEl.appendChild(el("div", { className: "model-role" }, roleChildren));
  }
  syncWorkspaceButtons();
}

function cooldownRemainingText(untilIso: string | null): string | null {
  if (!untilIso) return null;
  const ms = Date.parse(untilIso) - Date.now();
  if (Number.isNaN(ms) || ms <= 0) return null;
  const secs = Math.ceil(ms / 1000);
  if (secs < 60) return `${secs}s cooldown`;
  const mins = Math.ceil(secs / 60);
  if (mins < 60) return `${mins}m cooldown`;
  const h = Math.floor(mins / 60);
  const m = mins % 60;
  return m ? `${h}h ${m}m cooldown` : `${h}h cooldown`;
}

function renderProviders(providers: Record<string, ProviderStatus>, threshold: number): void {
  const container = document.getElementById("providers-panel");
  if (!container) return;
  container.replaceChildren();
  const entries = Object.entries(providers);
  if (entries.length === 0) {
    container.className = "muted";
    container.textContent = "No providers configured.";
    return;
  }
  container.className = "";
  for (const [name, info] of entries) {
    const pct = Math.min(100, Math.max(0, Math.round((info.usage_ratio || 0) * 100)));
    const fillClass =
      info.usage_ratio >= 1 ? "bar-fill full" : info.usage_ratio >= threshold ? "bar-fill high" : "bar-fill";
    const bar = el("div", { className: "bar-wrap" }, [el("div", { className: fillClass })]);
    (bar.firstElementChild as HTMLElement).style.width = `${pct}%`;

    const rightItems: (HTMLElement | Text)[] = [
      bar,
      el("span", { className: "mono", text: `${pct}%` }),
    ];
    const cd = cooldownRemainingText(info.cooldown_until);
    if (cd) {
      rightItems.push(el("span", { className: "badge err", text: cd }));
      const clearBtn = el("button", { text: "Clear" });
      clearBtn.type = "button";
      clearBtn.disabled = busy;
      clearBtn.addEventListener("click", () => {
        void runMutation("app_clear_cooldown", { provider: name }, `Cleared cooldown for ${name}.`);
      });
      rightItems.push(clearBtn);
    }

    const row = el("div", { className: "provider-row" }, [
      el("div", {}, [
        el("strong", { text: name }),
        document.createTextNode(" "),
        el("span", { className: "mono muted", text: info.model || "(unpinned)" }),
      ]),
      el("div", { className: "actions" }, rightItems),
    ]);
    container.appendChild(row);
  }
}

function renderDaily(rows: DailyRow[]): void {
  const container = document.getElementById("daily-panel");
  if (!container) return;
  container.replaceChildren();
  if (!rows || rows.length === 0) {
    container.className = "muted";
    container.textContent = "No daily savings recorded yet.";
    return;
  }
  container.className = "";
  const table = el("table");
  const thead = el("thead", {}, [
    el("tr", {}, [
      el("th", { text: "Day" }),
      el("th", { className: "right", text: "Local" }),
      el("th", { className: "right", text: "Cloud" }),
      el("th", { className: "right", text: "Compress" }),
      el("th", { className: "right", text: "Cache" }),
      el("th", { className: "right", text: "Tier0" }),
    ]),
  ]);
  const tbody = el("tbody");
  for (const r of rows.slice(0, 7)) {
    tbody.appendChild(
      el("tr", {}, [
        el("td", { className: "mono", text: r.day }),
        el("td", { className: "right mono", text: r.local_tokens.toLocaleString() }),
        el("td", { className: "right mono", text: r.cloud_tokens.toLocaleString() }),
        el("td", { className: "right mono", text: r.compression_tokens.toLocaleString() }),
        el("td", { className: "right mono", text: `${r.cache_hits} (${r.cache_tokens_saved.toLocaleString()})` }),
        el("td", { className: "right mono", text: String(r.tier0_runs) }),
      ]),
    );
  }
  table.append(thead, tbody);
  container.appendChild(table);
  const todayUtc = new Date().toISOString().slice(0, 10);
  if (rows[0].day !== todayUtc) {
    const note = el("div", {
      className: "muted",
      text: "No compress / Tier 0 / cache runs recorded today yet (use ai-wrap check or compress).",
    });
    note.style.marginTop = "6px";
    container.appendChild(note);
  }
}

function formatDurationMs(ms: number): string {
  if (!Number.isFinite(ms) || ms < 0) return "0ms";
  if (ms < 1000) return `${Math.round(ms)}ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)}s`;
  const secs = Math.round(ms / 1000);
  return `${Math.floor(secs / 60)}m ${secs % 60}s`;
}

function formatCompressionTokens(c: RecentCompression): string {
  const raw = c.raw_est_tokens ?? 0;
  if (raw > 0) {
    const emitted = c.emitted_est_tokens ?? 0;
    const net = c.net_tokens_saved ?? 0;
    return `${raw}→${emitted}t (-${net}t)`;
  }
  return `${(c.prompt_tokens ?? 0) + (c.eval_tokens ?? 0)}t`;
}

function formatCompressionStatus(c: RecentCompression): string {
  if ((c.raw_est_tokens ?? 0) > 0 && c.mode) {
    const fid = c.fidelity_status && c.fidelity_status !== "not_applicable" ? ` · ${c.fidelity_status}` : "";
    return `${c.mode}${fid}`;
  }
  return c.status;
}

function renderRecent(recent: StatusReport["recent"]): void {
  const reqEl = document.getElementById("requests-panel");
  if (reqEl) {
    reqEl.replaceChildren();
    if (!recent.requests.length) {
      reqEl.className = "muted";
      reqEl.textContent = "No proxied requests yet.";
    } else {
      reqEl.className = "";
      const table = el("table");
      const tbody = el("tbody");
      for (const r of recent.requests.slice(0, 5)) {
        tbody.appendChild(
          el("tr", {}, [
            el("td", { className: "mono", text: r.provider }),
            el("td", { className: "mono", text: String(r.status) }),
            el("td", { className: "right mono nowrap", text: `${r.prompt_tokens + r.completion_tokens}t` }),
            el("td", { className: "right mono nowrap", text: formatDurationMs(r.latency_ms) }),
          ]),
        );
      }
      table.appendChild(tbody);
      reqEl.appendChild(table);
    }
  }

  const cmpEl = document.getElementById("compressions-panel");
  if (cmpEl) {
    cmpEl.replaceChildren();
    if (!recent.compressions.length) {
      cmpEl.className = "muted";
      cmpEl.textContent = "No compression runs yet.";
    } else {
      cmpEl.className = "";
      const table = el("table");
      const tbody = el("tbody");
      for (const c of recent.compressions.slice(0, 5)) {
        tbody.appendChild(
          el("tr", {}, [
            el("td", { className: "mono", text: c.kind }),
            el("td", { className: "mono", text: formatCompressionStatus(c) }),
            el("td", { className: "right mono nowrap", text: formatCompressionTokens(c) }),
            el("td", { className: "right mono nowrap", text: formatDurationMs(c.total_ms) }),
          ]),
        );
      }
      table.appendChild(tbody);
      cmpEl.appendChild(table);
    }
  }
}

function syncProviderChips(): void {
  const providerInput = document.getElementById("cooldown-provider") as HTMLInputElement | null;
  const chipsEl = document.getElementById("sub-chips");
  if (!chipsEl) return;
  const current = providerInput?.value.trim().toLowerCase() ?? "";
  for (const node of chipsEl.querySelectorAll("button")) {
    node.classList.toggle("active", node.textContent === current);
  }
}

function renderReport(report: StatusReport): void {
  currentReport = report;
  const ver = document.getElementById("version-label");
  if (ver) ver.textContent = `v${report.version}`;
  if (!userPickedProvider) {
    const providerInput = document.getElementById("cooldown-provider") as HTMLInputElement | null;
    if (providerInput) {
      const detected = report.handoff?.hook_receipt?.session_start?.format?.trim().toLowerCase() || "antigravity";
      providerInput.value = detected;
      syncProviderChips();
    }
  }
  renderPresets(report);
  renderHandoff(report.handoff, report.setup);
  renderSavings(report);
  renderModels(report.models);
  renderProviders(report.providers, report.failover_threshold);
  renderDaily(report.daily_savings);
  renderRecent(report.recent);
}

function handleToolResult(
  result: { isError?: boolean; structuredContent?: unknown; content?: Array<{ type?: string; text?: string }> },
  successMessage?: string,
): void {
  if (result.isError) {
    const errText = result.content?.find((c) => c.type === "text")?.text ?? "Tool call failed.";
    setBanner(errText, true);
    return;
  }
  const report = extractReport(result);
  if (report) {
    receivedInitialResult = true;
    renderReport(report);
    const cacheNotice = report.model_switch?.cache_notice;
    const msg = cacheNotice && successMessage ? `${successMessage} ${cacheNotice}` : (successMessage ?? cacheNotice ?? "");
    setBanner(msg);
  } else {
    setBanner("Status payload did not include structured data.", true);
  }
}

async function tryCopyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Sandboxed webviews may block navigator.clipboard; fall back below.
  }
  const tmp = document.createElement("textarea");
  tmp.value = text;
  tmp.setAttribute("readonly", "");
  tmp.style.position = "fixed";
  tmp.style.left = "-9999px";
  tmp.style.top = "0";
  tmp.style.opacity = "0";
  document.body.appendChild(tmp);
  tmp.focus();
  tmp.select();
  try {
    return document.execCommand("copy");
  } catch {
    return false;
  } finally {
    document.body.removeChild(tmp);
  }
}

async function showResumeBrief(report: StatusReport): Promise<void> {
  if (!report.resume_brief) return;
  const box = document.getElementById("resume-brief-box") as HTMLTextAreaElement | null;
  if (box) {
    box.value = report.resume_brief;
    box.classList.remove("hidden");
  }
  const copied = await tryCopyText(report.resume_brief);
  const shims = report.refreshed_shims?.length ? ` (synced ${report.refreshed_shims.join(", ")})` : "";
  const msg = copied
    ? `Copied cross-IDE resume brief${shims}.`
    : `Prepared resume brief below${shims} — press Ctrl+C to copy.`;
  setBanner(msg);
  setResumeStatus(msg);
}

async function runMutation(
  name: string,
  args: Record<string, unknown>,
  successMessage?: string,
): Promise<StatusReport | null> {
  if (busy) return null;
  const token = beginBusy();
  setBanner(`Running ${name}…`);
  try {
    const result = await app.callServerTool({ name, arguments: args });
    handleToolResult(result, successMessage);
    return result.isError ? null : extractReport(result);
  } catch (err) {
    setBanner(err instanceof Error ? err.message : String(err), true);
    return null;
  } finally {
    endBusy(token);
  }
}

function extractModelsInventory(result: {
  structuredContent?: unknown;
  content?: Array<{ type?: string; text?: string }>;
}): ModelsInventory | null {
  const sc = result.structuredContent as { models_inventory?: unknown } | undefined;
  if (sc?.models_inventory && typeof sc.models_inventory === "object") {
    return sc.models_inventory as ModelsInventory;
  }
  return null;
}

async function probeModels(): Promise<void> {
  if (busy) return;
  const token = beginBusy();
  setBanner("Scanning local runtime & models…");
  try {
    const result = await app.callServerTool({ name: "app_probe_models", arguments: {} });
    if (result.isError) {
      const errText = result.content?.find((c) => c.type === "text")?.text ?? "Model scan failed.";
      setBanner(errText, true);
      return;
    }
    const inv = extractModelsInventory(result);
    if (!inv) {
      setBanner("Model inventory response was incomplete.", true);
      return;
    }
    modelsInventory = inv;
    dirtyModelsDraft = {
      router: currentReport?.models?.router ?? inv.configured.router,
      coder: currentReport?.models?.coder ?? inv.configured.coder,
      embed_model: currentReport?.models?.embed_model ?? inv.configured.embed_model,
    };
    renderModels(currentReport?.models);
    const caps = resolveCapabilities(currentReport?.models, inv);
    if (caps.backend === "none") {
      setBanner(
        caps.can_embed ? "Deterministic-only chat (split embeddings active)." : "Deterministic-only mode (no local LLM).",
      );
    } else if (inv.reachable) {
      setBanner(`Scanned ${caps.backend} (${inv.installed.length} models).`);
    } else {
      setBanner(
        `${caps.backend} offline — showing configured models${caps.can_pull ? " and pull commands" : ""}.`,
      );
    }
  } catch (err) {
    setBanner(err instanceof Error ? err.message : String(err), true);
  } finally {
    endBusy(token);
  }
}

async function saveModels(): Promise<void> {
  if (busy || !dirtyModelsDraft) return;
  const base = currentReport?.models ?? modelsInventory?.configured;
  if (!base) return;
  const args: Record<string, unknown> = {
    profile: currentReport?.models?.active_profile ?? modelsInventory?.active_profile,
  };
  let changed = 0;
  for (const [role] of PICKER_ROLES) {
    if (dirtyModelsDraft[role] && dirtyModelsDraft[role] !== base[role]) {
      args[role] = dirtyModelsDraft[role];
      changed += 1;
    }
  }
  if (!changed) return;
  const updated = await runMutation("app_set_models", args, "Updated local model selections.");
  if (updated) {
    dirtyModelsDraft = null;
    if (modelsInventory && updated.model_switch?.models) {
      modelsInventory.configured = updated.model_switch.models;
    }
    renderModels(updated.models);
  }
}

function updateHandoffTokenEst(text: string): void {
  const tokEl = document.getElementById("handoff-token-est");
  if (tokEl) tokEl.textContent = `~${Math.ceil(text.length / 4)} tok`;
}

function openHandoffDrawer(): void {
  if (!currentReport?.handoff) return;
  const h = currentReport.handoff;
  pendingHandoffSummary = [
    `ai-wrap status (${currentReport.preset}, ${h.stale_commits} stale commits):`,
    `- Objective: ${h.objective || "(not set)"}`,
    `- Next action: ${h.next_action || "(not set)"}`,
  ].join("\n");
  const drawer = document.getElementById("handoff-drawer");
  const preview = document.getElementById("handoff-preview-text") as HTMLTextAreaElement | null;
  const freshNote = document.getElementById("handoff-fresh-note");
  if (preview) preview.value = pendingHandoffSummary;
  updateHandoffTokenEst(pendingHandoffSummary);
  if (freshNote) {
    if (currentHookFresh) {
      freshNote.textContent = "Startup hook already injected this brief recently; posting again uses a chat turn.";
      freshNote.classList.remove("hidden");
    } else {
      freshNote.textContent = "";
      freshNote.classList.add("hidden");
    }
  }
  drawer?.classList.remove("hidden");
  syncWorkspaceButtons();
  preview?.focus();
}

function closeHandoffDrawer(): void {
  document.getElementById("handoff-drawer")?.classList.add("hidden");
}

async function attachHandoffToChat(): Promise<void> {
  const text = pendingHandoffSummary.trim();
  if (!text) return;
  try {
    await app.updateModelContext({
      content: [
        {
          type: "text",
          text,
          _meta: { "com.google.antigravity/ui": { label: "ai-wrap handoff" } },
        },
      ] as never,
    });
    handoffAttachedToChat = true;
    closeHandoffDrawer();
    syncWorkspaceButtons();
    setBanner("Attached handoff to your next chat message — edit/add anything in chat and press Enter to send.");
  } catch (err) {
    setBanner(err instanceof Error ? err.message : String(err), true);
  }
}

async function clearAttachedHandoff(): Promise<void> {
  try {
    await app.updateModelContext({ content: [] });
    handoffAttachedToChat = false;
    syncWorkspaceButtons();
    setBanner("Cleared attached handoff from chat.");
  } catch (err) {
    setBanner(err instanceof Error ? err.message : String(err), true);
  }
}

async function copyHandoffDraft(): Promise<void> {
  const text = pendingHandoffSummary.trim();
  if (!text) return;
  const copied = await tryCopyText(text);
  setBanner(copied ? "Copied handoff draft to clipboard." : "Clipboard blocked — select text above and press Ctrl+C.", !copied);
}

async function confirmSendHandoffToChat(): Promise<void> {
  const text = pendingHandoffSummary.trim();
  if (!text) return;
  try {
    await app.sendMessage({ role: "user", content: [{ type: "text", text }] });
    closeHandoffDrawer();
    setBanner("Sent handoff summary to chat.");
  } catch (err) {
    setBanner(err instanceof Error ? err.message : String(err), true);
  }
}

function applyContext(ctx?: McpUiHostContext): void {
  if (!ctx) return;
  if (ctx.theme) applyDocumentTheme(ctx.theme);
  if (ctx.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
}

function renderResumePickers(providerInput: HTMLInputElement | null): void {
  const chipsEl = document.getElementById("sub-chips");
  if (chipsEl) {
    chipsEl.replaceChildren();
    for (const sub of SUB_PRESETS) {
      const chip = el("button", { className: "chip", text: sub });
      chip.type = "button";
      chip.addEventListener("click", () => {
        userPickedProvider = true;
        if (providerInput) {
          providerInput.value = sub;
          syncProviderChips();
        }
      });
      chipsEl.appendChild(chip);
    }
    providerInput?.addEventListener("input", () => {
      userPickedProvider = true;
      syncProviderChips();
    });
    syncProviderChips();
  }

  const durEl = document.getElementById("duration-buttons");
  const customRow = document.getElementById("custom-duration-row");
  if (durEl) {
    const renderDur = (): void => {
      durEl.replaceChildren();
      for (const [mins, label] of DURATIONS) {
        const btn = el("button", { className: !useCustomDuration && mins === selectedDurationMins ? "active" : "", text: label });
        btn.type = "button";
        btn.disabled = busy;
        btn.addEventListener("click", () => {
          useCustomDuration = false;
          selectedDurationMins = mins;
          customRow?.classList.add("hidden");
          renderDur();
        });
        durEl.appendChild(btn);
      }
      const customBtn = el("button", { className: useCustomDuration ? "active" : "", text: "Custom" });
      customBtn.type = "button";
      customBtn.disabled = busy;
      customBtn.addEventListener("click", () => {
        useCustomDuration = true;
        customRow?.classList.remove("hidden");
        renderDur();
      });
      durEl.appendChild(customBtn);
    };
    renderDur();
  }
}

function readCooldownMinutes(): number | null {
  if (!useCustomDuration) return selectedDurationMins;
  const hRaw = (document.getElementById("cooldown-custom-hours") as HTMLInputElement | null)?.value.trim() ?? "0";
  const mRaw = (document.getElementById("cooldown-custom-mins") as HTMLInputElement | null)?.value.trim() ?? "0";
  const hours = hRaw === "" ? 0 : Number(hRaw);
  const mins = mRaw === "" ? 0 : Number(mRaw);
  if (!Number.isInteger(hours) || !Number.isInteger(mins) || hours < 0 || mins < 0) return null;
  const total = hours * 60 + mins;
  return total >= 1 && total <= 10080 ? total : null;
}

async function main(): Promise<void> {
  const presetDetails = document.getElementById("preset-details") as HTMLDetailsElement | null;
  presetDetails?.addEventListener("toggle", () => {
    if (lastAutoPresetOpen !== null && presetDetails.open === lastAutoPresetOpen) {
      lastAutoPresetOpen = null;
      return;
    }
    lastAutoPresetOpen = null;
    userToggledPreset = true;
  });

  const refreshBtn = document.getElementById("refresh-btn");
  refreshBtn?.addEventListener("click", () => {
    void runMutation("app_refresh_status", {}, "Refreshed.");
  });

  const sendBtn = document.getElementById("send-handoff-btn");
  sendBtn?.addEventListener("click", () => {
    openHandoffDrawer();
  });

  const previewEl = document.getElementById("handoff-preview-text") as HTMLTextAreaElement | null;
  previewEl?.addEventListener("input", () => {
    pendingHandoffSummary = previewEl.value;
    updateHandoffTokenEst(pendingHandoffSummary);
    syncWorkspaceButtons();
  });

  document.getElementById("attach-handoff-btn")?.addEventListener("click", () => {
    void attachHandoffToChat();
  });
  document.getElementById("clear-attached-handoff-btn")?.addEventListener("click", () => {
    void clearAttachedHandoff();
  });
  document.getElementById("copy-handoff-btn")?.addEventListener("click", () => {
    void copyHandoffDraft();
  });
  document.getElementById("confirm-send-handoff-btn")?.addEventListener("click", () => {
    void confirmSendHandoffToChat();
  });
  document.getElementById("cancel-send-handoff-btn")?.addEventListener("click", () => {
    closeHandoffDrawer();
  });

  document.getElementById("scan-models-btn")?.addEventListener("click", () => {
    void probeModels();
  });
  document.getElementById("save-models-btn")?.addEventListener("click", () => {
    void saveModels();
  });

  const providerInput = document.getElementById("cooldown-provider") as HTMLInputElement | null;
  renderResumePickers(providerInput);

  document.getElementById("mark-cooldown-btn")?.addEventListener("click", () => {
    const provider = providerInput?.value.trim() ?? "";
    if (!provider) {
      const msg = "Pick a subscription chip or enter a provider name first.";
      setBanner(msg, true);
      setResumeStatus(msg, true);
      providerInput?.focus();
      return;
    }
    const mins = readCooldownMinutes();
    if (mins === null) {
      const msg = "Enter a valid cooldown duration (1 minute to 168 hours).";
      setBanner(msg, true);
      setResumeStatus(msg, true);
      return;
    }
    void runMutation("app_set_cooldown", { provider, duration_minutes: mins }, `Marked ${provider} in cooldown.`).then(
      (report) => {
        if (report) setResumeStatus(`Marked ${provider} in cooldown.`);
      },
    );
  });

  document.getElementById("prepare-resume-btn")?.addEventListener("click", () => {
    void runMutation("app_prepare_resume", {}).then((report) => {
      if (report) {
        return showResumeBrief(report);
      }
      return undefined;
    });
  });

  app.onhostcontextchanged = (ctx) => applyContext(ctx);
  app.ontoolinput = () => setBanner("Loading ai-wrap status…");
  app.ontoolresult = (result) => handleToolResult(result);

  await app.connect();
  applyContext(app.getHostContext());

  const caps = app.getHostCapabilities();
  hostCanUpdateContext = Boolean(caps?.updateModelContext);
  hostCanSendMessage = Boolean(caps?.message);
  if ((hostCanUpdateContext || hostCanSendMessage) && sendBtn) {
    sendBtn.classList.remove("hidden");
  }
  document.getElementById("attach-handoff-btn")?.classList.toggle("hidden", !hostCanUpdateContext);
  const sendNowBtn = document.getElementById("confirm-send-handoff-btn");
  if (sendNowBtn) {
    sendNowBtn.classList.toggle("hidden", !hostCanSendMessage);
    sendNowBtn.classList.toggle("active", !hostCanUpdateContext && hostCanSendMessage);
  }
  syncWorkspaceButtons();

  window.setTimeout(() => {
    if (!receivedInitialResult) {
      void runMutation("app_refresh_status", {});
    }
  }, 250);
}

void main().catch((err) => {
  setBanner(err instanceof Error ? err.message : String(err), true);
});
