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
}

interface LastVerification {
  check: string;
  ok: boolean;
  returncode: number;
  duration_ms: number;
  ts: string;
}

interface HandoffInfo {
  objective: string;
  next_action: string;
  active_provider: string;
  stale_commits: number;
  last_verification?: LastVerification | null;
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

interface UsageSummary {
  totals_24h: { requests: number; total_tokens: number; est_cost_usd: number };
  runaway_alerts: number;
}

interface ContextBudgetSummary {
  total_tokens: number;
  window_tokens: number;
  utilization_pct: number;
  warning_count: number;
}

interface StatusReport {
  version: string;
  preset: string;
  failover_threshold: number;
  providers: Record<string, ProviderStatus>;
  roi: RoiInfo;
  daily_savings: DailyRow[];
  recent: { requests: RecentRequest[]; compressions: RecentCompression[] };
  handoff: HandoffInfo | null;
  usage_summary?: UsageSummary;
  context_budget?: ContextBudgetSummary;
  resume_brief?: string;
  refreshed_shims?: string[];
}

const PRESETS = ["max_quality", "balanced", "quota_saver"] as const;
const SUB_PRESETS = ["antigravity", "cline", "claude", "cursor", "copilot", "local"] as const;
const DURATIONS: ReadonlyArray<readonly [number, string]> = [
  [60, "1h"],
  [300, "5h"],
  [1440, "24h"],
];

const app = new App({ name: "ai-wrap-status", version: "0.8.3" });

let currentReport: StatusReport | null = null;
let busy = false;
let receivedInitialResult = false;
let selectedDurationMins = 300;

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

function syncWorkspaceButtons(): void {
  const hasHandoff = Boolean(currentReport?.handoff);
  const sendBtn = document.getElementById("send-handoff-btn") as HTMLButtonElement | null;
  if (sendBtn) {
    sendBtn.disabled = busy || !hasHandoff;
    sendBtn.title = hasHandoff ? "Send compact handoff summary to chat" : "Run ai-wrap init in this workspace first";
  }
  const prepBtn = document.getElementById("prepare-resume-btn") as HTMLButtonElement | null;
  if (prepBtn) {
    prepBtn.disabled = busy || !hasHandoff;
    prepBtn.title = hasHandoff
      ? "Refresh handoff & active IDE shims and copy resume brief"
      : "Run ai-wrap init in this workspace first";
  }
}

function setResumeStatus(message: string, isError = false): void {
  const elNode = document.getElementById("resume-status");
  if (!elNode) return;
  elNode.textContent = message;
  elNode.style.color = isError ? "var(--err)" : "";
}

function setBusy(nextBusy: boolean): void {
  busy = nextBusy;
  for (const control of document.querySelectorAll("button, input")) {
    (control as HTMLButtonElement | HTMLInputElement).disabled = nextBusy;
  }
  syncWorkspaceButtons();
}

function extractReport(result: { structuredContent?: unknown; content?: Array<{ type?: string; text?: string }> }): StatusReport | null {
  if (result.structuredContent && typeof result.structuredContent === "object") {
    return result.structuredContent as StatusReport;
  }
  const textBlock = result.content?.find((c) => c.type === "text" && typeof c.text === "string");
  if (!textBlock?.text) return null;
  try {
    const parsed = JSON.parse(textBlock.text) as Partial<StatusReport>;
    if (parsed && typeof parsed.preset === "string" && parsed.roi) {
      return parsed as StatusReport;
    }
  } catch {
    // Non-JSON text summary is expected when structuredContent is missing
  }
  return null;
}

function renderPresets(activePreset: string): void {
  const container = document.getElementById("preset-buttons");
  if (!container) return;
  container.replaceChildren();
  for (const preset of PRESETS) {
    const btn = el("button", {
      className: preset === activePreset ? "active" : "",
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

function renderHandoff(handoff: HandoffInfo | null): void {
  const container = document.getElementById("handoff-panel");
  if (!container) return;
  container.replaceChildren();
  syncWorkspaceButtons();
  if (!handoff) {
    container.className = "muted";
    container.textContent = "No .ai-context/ initialized in this workspace.";
    return;
  }
  container.className = "";
  const badgeClass = handoff.stale_commits > 0 ? "badge warn" : "badge ok";
  const badgeText = handoff.stale_commits > 0 ? `stale (${handoff.stale_commits} commits)` : "fresh";
  container.appendChild(
    el("div", { className: "kv" }, [
      el("span", { className: badgeClass, text: badgeText }),
      document.createTextNode("  active: "),
      el("span", { className: "mono", text: handoff.active_provider || "none" }),
    ]),
  );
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
}

function renderRoi(
  roi: RoiInfo,
  usageSummary?: UsageSummary,
  contextBudget?: ContextBudgetSummary,
): void {
  const container = document.getElementById("roi-panel");
  if (!container) return;
  container.replaceChildren();
  const items: Array<[string, string, string?]> = [
    ["Offload", `${Math.round((roi.offload_ratio || 0) * 100)}%`],
    ["Local tok", (roi.local_tokens || 0).toLocaleString()],
    ["Compress tok", (roi.compression_tokens || 0).toLocaleString()],
    ["Cache hits", `${roi.cache_hits || 0}`, `${(roi.cache_tokens_saved || 0).toLocaleString()}t saved`],
    ["Est. saved", `$${(roi.est_cost_saved_usd || 0).toFixed(4)}`],
  ];
  if (usageSummary) {
    items.push([
      "24h usage",
      `${usageSummary.totals_24h.total_tokens.toLocaleString()}t`,
      `$${usageSummary.totals_24h.est_cost_usd.toFixed(3)}`,
    ]);
  }
  if (contextBudget) {
    const warn = contextBudget.warning_count > 0 ? ` · ${contextBudget.warning_count}w` : "";
    items.push(["Context", `${contextBudget.total_tokens.toLocaleString()}t`, `${contextBudget.utilization_pct}%${warn}`]);
  }
  for (const [label, value, sub] of items) {
    const children = [
      el("div", { className: "kpi-label", text: label }),
      el("div", { className: "kpi-value", text: value }),
    ];
    if (sub) {
      children.push(el("div", { className: "kpi-sub", text: sub }));
    }
    container.appendChild(el("div", { className: "kpi" }, children));
  }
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
            el("td", { className: "right mono", text: `${r.prompt_tokens + r.completion_tokens}t` }),
            el("td", { className: "right mono", text: `${r.latency_ms}ms` }),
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
            el("td", { className: "mono", text: c.status }),
            el("td", { className: "right mono", text: `${c.prompt_tokens + c.eval_tokens}t` }),
            el("td", { className: "right mono", text: `${c.total_ms}ms` }),
          ]),
        );
      }
      table.appendChild(tbody);
      cmpEl.appendChild(table);
    }
  }
}

function renderReport(report: StatusReport): void {
  currentReport = report;
  const ver = document.getElementById("version-label");
  if (ver) ver.textContent = `v${report.version}`;
  renderPresets(report.preset);
  renderHandoff(report.handoff);
  renderRoi(report.roi, report.usage_summary, report.context_budget);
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
    setBanner(successMessage ?? "");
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
  const box = document.getElementById("resume-brief-box") as HTMLTextAreaElement | null;
  if (box) {
    box.focus();
    box.select();
    try {
      return document.execCommand("copy");
    } catch {
      return false;
    } finally {
      box.setSelectionRange(0, 0);
      box.blur();
    }
  }
  return false;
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
  setBusy(true);
  setBanner(`Running ${name}…`);
  try {
    const result = await app.callServerTool({ name, arguments: args });
    handleToolResult(result, successMessage);
    return result.isError ? null : extractReport(result);
  } catch (err) {
    setBanner(err instanceof Error ? err.message : String(err), true);
    return null;
  } finally {
    setBusy(false);
  }
}

async function sendHandoffToChat(): Promise<void> {
  if (!currentReport?.handoff) return;
  const h = currentReport.handoff;
  const summary = [
    `ai-wrap status (${currentReport.preset}, ${h.stale_commits} stale commits):`,
    `- Objective: ${h.objective || "(not set)"}`,
    `- Next action: ${h.next_action || "(not set)"}`,
  ].join("\n");
  try {
    await app.sendMessage({ role: "user", content: [{ type: "text", text: summary }] });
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
    const syncChips = (): void => {
      const current = providerInput?.value.trim().toLowerCase() ?? "";
      for (const node of chipsEl.querySelectorAll("button")) {
        node.classList.toggle("active", node.textContent === current);
      }
    };
    chipsEl.replaceChildren();
    for (const sub of SUB_PRESETS) {
      const chip = el("button", { className: "chip", text: sub });
      chip.type = "button";
      chip.addEventListener("click", () => {
        if (providerInput) {
          providerInput.value = sub;
          syncChips();
        }
      });
      chipsEl.appendChild(chip);
    }
    providerInput?.addEventListener("input", syncChips);
  }

  const durEl = document.getElementById("duration-buttons");
  if (durEl) {
    const renderDur = (): void => {
      durEl.replaceChildren();
      for (const [mins, label] of DURATIONS) {
        const btn = el("button", { className: mins === selectedDurationMins ? "active" : "", text: label });
        btn.type = "button";
        btn.disabled = busy;
        btn.addEventListener("click", () => {
          selectedDurationMins = mins;
          renderDur();
        });
        durEl.appendChild(btn);
      }
    };
    renderDur();
  }
}

async function main(): Promise<void> {
  const refreshBtn = document.getElementById("refresh-btn");
  refreshBtn?.addEventListener("click", () => {
    void runMutation("app_refresh_status", {}, "Refreshed.");
  });

  const sendBtn = document.getElementById("send-handoff-btn");
  sendBtn?.addEventListener("click", () => {
    void sendHandoffToChat();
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
    const mins = selectedDurationMins;
    void runMutation("app_set_cooldown", { provider, duration_minutes: mins }, `Marked ${provider} in cooldown.`).then(
      (report) => {
        if (report) setResumeStatus(`Marked ${provider} in cooldown.`);
      },
    );
  });

  document.getElementById("prepare-resume-btn")?.addEventListener("click", () => {
    const provider = providerInput?.value.trim() ?? "";
    const mins = selectedDurationMins;
    const args: Record<string, unknown> = provider ? { cooldown_provider: provider, duration_minutes: mins } : {};
    void runMutation("app_prepare_resume", args).then((report) => {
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
  if (caps?.message && sendBtn) {
    sendBtn.classList.remove("hidden");
  }

  window.setTimeout(() => {
    if (!receivedInitialResult) {
      void runMutation("app_refresh_status", {});
    }
  }, 250);
}

void main().catch((err) => {
  setBanner(err instanceof Error ? err.message : String(err), true);
});
