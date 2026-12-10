/**
 * Native ai-wrap dashboard for VS Code (webview). Works 100% proxy-free: the extension host feeds it
 * `ai-wrap status --json` (or the proxy's /api/status when `ai-wrap serve` is running).
 *
 * Security: strict CSP with a per-render nonce, and every dynamic value is rendered through
 * `textContent` / `createElement` (never via HTML string injection).
 */
export function renderDashboardHtml(nonce: string): string {
  return `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'nonce-${nonce}';" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>ai-wrap</title>
<style>
  body { font-family: var(--vscode-font-family); font-size: var(--vscode-font-size); color: var(--vscode-foreground);
    background: var(--vscode-editor-background); margin: 0; padding: 0 16px 24px; }
  .banner { position: sticky; top: 0; z-index: 5; margin: 0 -16px 12px; padding: 0; min-height: 0; overflow: hidden;
    background: var(--vscode-editorWidget-background); color: var(--vscode-foreground); max-height: 0; }
  .banner.visible { padding: 8px 16px; max-height: 120px; border-bottom: 1px solid var(--vscode-panel-border); }
  .banner.error { color: var(--vscode-errorForeground); }
  header { display: flex; align-items: center; gap: 8px; padding: 14px 0 6px; flex-wrap: wrap; }
  header h1 { font-size: 1.3em; margin: 0; }
  .spacer { flex: 1; }
  .muted { color: var(--vscode-descriptionForeground); }
  .mono { font-family: var(--vscode-editor-font-family); }
  .card { border: 1px solid var(--vscode-panel-border); border-radius: 6px; padding: 10px 14px; margin: 12px 0; }
  .card h2 { font-size: 0.8em; text-transform: uppercase; letter-spacing: 0.06em; margin: 0 0 8px;
    color: var(--vscode-descriptionForeground); }
  button { font: inherit; cursor: pointer; border: 1px solid var(--vscode-button-border, transparent);
    background: var(--vscode-button-secondaryBackground); color: var(--vscode-button-secondaryForeground);
    padding: 3px 10px; border-radius: 4px; margin: 2px 4px 2px 0; }
  button:hover:not(:disabled) { background: var(--vscode-button-secondaryHoverBackground); }
  button.active, button.primary { background: var(--vscode-button-background); color: var(--vscode-button-foreground); }
  button:disabled { opacity: 0.5; cursor: not-allowed; }
  .pill { display: inline-block; padding: 0 8px; border-radius: 10px; border: 1px solid var(--vscode-panel-border);
    font-size: 0.85em; margin-right: 6px; }
  .pill.ok { color: var(--vscode-testing-iconPassed, #3fb950); }
  .pill.warn { color: var(--vscode-editorWarning-foreground, #d29922); }
  .pill.err { color: var(--vscode-errorForeground, #f85149); }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(130px, 1fr)); gap: 8px; }
  .kpi { border: 1px solid var(--vscode-panel-border); border-radius: 6px; padding: 6px 10px; }
  .kpi .label { font-size: 0.8em; color: var(--vscode-descriptionForeground); }
  .kpi .value { font-size: 1.15em; font-weight: 600; font-family: var(--vscode-editor-font-family); }
  .kpi .sub { font-size: 0.78em; color: var(--vscode-descriptionForeground); }
  .row { display: flex; align-items: center; gap: 8px; padding: 4px 0; flex-wrap: wrap;
    border-top: 1px solid var(--vscode-panel-border); }
  .row:first-of-type { border-top: none; }
  input { font: inherit; color: var(--vscode-input-foreground); background: var(--vscode-input-background);
    border: 1px solid var(--vscode-input-border, var(--vscode-panel-border)); border-radius: 4px; padding: 3px 8px;
    width: 200px; }
</style>
</head>
<body>
<div id="banner" class="banner"></div>
<header>
  <h1>ai-wrap</h1>
  <span id="version" class="muted mono"></span>
  <span id="source" class="pill"></span>
  <span class="spacer"></span>
  <button id="proxy-btn" type="button" style="display:none">Open Proxy URL</button>
  <button id="refresh-btn" type="button">Refresh</button>
</header>
<div id="presets" class="card"></div>
<div id="handoff" class="card"></div>
<div id="roi" class="card"></div>
<div id="providers" class="card"></div>
<div id="resume" class="card"></div>
<script nonce="${nonce}">
(function () {
  "use strict";
  var vscode = acquireVsCodeApi();
  var PRESETS = ["max_quality", "balanced", "quota_saver"];
  var SUBS = ["cline", "antigravity", "claude", "cursor", "copilot", "local"];
  var DURATIONS = ["1h", "5h", "24h"];
  var state = { report: null, source: "cli", busy: false, provider: "", duration: "5h" };

  function byId(id) { return document.getElementById(id); }
  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }
  function button(label, handler, cls, needsHandoff) {
    var b = el("button", cls || "", label);
    b.type = "button";
    if (needsHandoff) b.dataset.needsHandoff = "1";
    b.addEventListener("click", handler);
    return b;
  }
  function hasHandoff() { return !!(state.report && state.report.handoff); }
  function applyDisabled() {
    var all = document.querySelectorAll("button");
    for (var i = 0; i < all.length; i++) {
      var b = all[i];
      b.disabled = state.busy || (b.dataset.needsHandoff === "1" && !hasHandoff());
      if (b.dataset.needsHandoff === "1" && !hasHandoff()) b.title = "Run ai-wrap init in this workspace first";
    }
  }
  function send(message) {
    if (state.busy) return;
    state.busy = true;
    applyDisabled();
    vscode.postMessage(message);
  }
  function banner(text, isError) {
    var b = byId("banner");
    b.textContent = text || "";
    b.className = text ? (isError ? "banner visible error" : "banner visible") : "banner";
  }
  function fmtRemaining(untilIso) {
    var mins = Math.max(0, Math.round((Date.parse(untilIso) - Date.now()) / 60000));
    if (mins >= 60) {
      var h = Math.floor(mins / 60);
      var m = mins % 60;
      return m ? h + "h " + m + "m" : h + "h";
    }
    return mins + "m";
  }
  function title(card, text) { card.appendChild(el("h2", "", text)); }
  function kpi(label, value, sub) {
    var box = el("div", "kpi");
    box.appendChild(el("div", "label", label));
    box.appendChild(el("div", "value", value));
    if (sub) box.appendChild(el("div", "sub", sub));
    return box;
  }

  function renderTop(report) {
    byId("version").textContent = "v" + report.version;
    var src = byId("source");
    src.textContent = state.source === "proxy" ? "proxy live" : "cli";
    src.className = state.source === "proxy" ? "pill ok" : "pill";
    byId("proxy-btn").style.display = state.source === "proxy" ? "" : "none";
  }

  function renderPresets(report) {
    var card = byId("presets");
    card.replaceChildren();
    title(card, "Routing preset");
    PRESETS.forEach(function (p) {
      card.appendChild(button(p, function () { send({ type: "setPreset", preset: p }); }, p === report.preset ? "active" : ""));
    });
  }

  function renderHandoff(report) {
    var card = byId("handoff");
    card.replaceChildren();
    title(card, "Handoff");
    var h = report.handoff;
    if (!h) {
      card.appendChild(el("div", "muted", ".ai-context/ is not initialized in this workspace."));
      card.appendChild(button("Init .ai-context/ + Cline shim", function () { send({ type: "initWorkspace" }); }, "primary"));
      return;
    }
    var line = el("div");
    var fresh = h.stale_commits > 0 ? h.stale_commits + " stale" : "fresh";
    line.appendChild(el("span", h.stale_commits > 0 ? "pill warn" : "pill ok", fresh));
    line.appendChild(el("span", "muted", "active: " + h.active_provider));
    card.appendChild(line);
    var v = h.last_verification;
    if (v) {
      var vline = el("div");
      vline.appendChild(el("span", v.ok ? "pill ok" : "pill err", "Tier 0 " + v.check + " " + (v.ok ? "PASS" : "FAIL")));
      vline.appendChild(el("span", "muted mono", v.duration_ms + "ms"));
      card.appendChild(vline);
    }
    var obj = el("div");
    obj.appendChild(el("strong", "", "Objective: "));
    obj.appendChild(document.createTextNode(h.objective || "(not set)"));
    card.appendChild(obj);
    var next = el("div");
    next.appendChild(el("strong", "", "Next: "));
    next.appendChild(document.createTextNode(h.next_action || "(not set)"));
    card.appendChild(next);
    card.appendChild(button("Update Handoff", function () { send({ type: "handoffUpdate" }); }));
  }

  function renderRoi(report) {
    var card = byId("roi");
    card.replaceChildren();
    title(card, "ROI & local savings");
    var roi = report.roi || {};
    var grid = el("div", "grid");
    grid.appendChild(kpi("Offload", Math.round((roi.offload_ratio || 0) * 100) + "%"));
    grid.appendChild(kpi("Local tok", (roi.local_tokens || 0).toLocaleString()));
    grid.appendChild(kpi("Compress tok", (roi.compression_tokens || 0).toLocaleString()));
    grid.appendChild(kpi("Cache hits", roi.cache_hits || 0, (roi.cache_tokens_saved || 0).toLocaleString() + "t saved"));
    grid.appendChild(kpi("Est. saved", "$" + (roi.est_cost_saved_usd || 0).toFixed(4)));
    var usage = report.usage_summary && report.usage_summary.totals_24h;
    if (usage) grid.appendChild(kpi("24h usage", (usage.total_tokens || 0).toLocaleString() + "t", "$" + (usage.est_cost_usd || 0).toFixed(3)));
    var ctx = report.context_budget;
    if (ctx) grid.appendChild(kpi("Context", (ctx.total_tokens || 0).toLocaleString() + "t", (ctx.utilization_pct || 0) + "%"));
    card.appendChild(grid);
  }

  function renderProviders(report) {
    var card = byId("providers");
    card.replaceChildren();
    title(card, "Providers & cooldowns");
    var names = Object.keys(report.providers || {});
    if (!names.length) card.appendChild(el("div", "muted", "No providers configured."));
    names.forEach(function (name) {
      var p = report.providers[name];
      var row = el("div", "row");
      row.appendChild(el("strong", "", name));
      row.appendChild(el("span", "muted mono", p.model || ""));
      row.appendChild(el("span", "spacer"));
      if (p.cooldown_until && Date.parse(p.cooldown_until) > Date.now()) {
        row.appendChild(el("span", "pill err", fmtRemaining(p.cooldown_until) + " cooldown"));
        row.appendChild(button("Clear", function () { send({ type: "clearCooldown", provider: name }); }));
      } else {
        row.appendChild(el("span", "muted", Math.round((p.usage_ratio || 0) * 100) + "%"));
      }
      card.appendChild(row);
    });
  }

  function syncChips() {
    var chips = byId("sub-chips").querySelectorAll("button");
    for (var i = 0; i < chips.length; i++) {
      chips[i].classList.toggle("active", chips[i].textContent === state.provider);
    }
    var durs = byId("dur-buttons").querySelectorAll("button");
    for (var j = 0; j < durs.length; j++) {
      durs[j].classList.toggle("active", durs[j].textContent === state.duration);
    }
  }

  function buildResume() {
    var card = byId("resume");
    title(card, "Switch & resume");
    var chips = el("div");
    chips.id = "sub-chips";
    SUBS.forEach(function (s) {
      chips.appendChild(button(s, function () { state.provider = s; byId("provider-input").value = s; syncChips(); }));
    });
    card.appendChild(chips);
    var input = el("input");
    input.id = "provider-input";
    input.placeholder = "subscription / provider";
    input.addEventListener("input", function () { state.provider = input.value.trim().toLowerCase(); syncChips(); });
    card.appendChild(input);
    var durs = el("span");
    durs.id = "dur-buttons";
    DURATIONS.forEach(function (d) {
      durs.appendChild(button(d, function () { state.duration = d; syncChips(); }));
    });
    card.appendChild(durs);
    var actions = el("div");
    actions.appendChild(button("Mark Cooldown", function () {
      if (!state.provider) { setStatus("Pick a subscription chip or enter a provider name first.", true); return; }
      send({ type: "markCooldown", provider: state.provider, duration: state.duration });
    }));
    actions.appendChild(button("Sync Shims & Copy Resume Brief", function () {
      send({ type: "prepareResume", provider: state.provider, duration: state.duration });
    }, "primary", true));
    card.appendChild(actions);
    var status = el("div", "muted");
    status.id = "resume-status";
    card.appendChild(status);
    syncChips();
  }

  function setStatus(text, isError) {
    var s = byId("resume-status");
    s.textContent = text;
    s.style.color = isError ? "var(--vscode-errorForeground)" : "";
    banner(text, isError);
  }

  function renderAll(payload) {
    state.report = payload.report;
    state.source = payload.source;
    renderTop(payload.report);
    renderPresets(payload.report);
    renderHandoff(payload.report);
    renderRoi(payload.report);
    renderProviders(payload.report);
    state.busy = false;
    applyDisabled();
  }

  window.addEventListener("message", function (event) {
    var msg = event.data || {};
    if (msg.type === "status") {
      renderAll(msg.payload);
    } else if (msg.type === "notice") {
      state.busy = false;
      if (msg.message) setStatus(msg.message, !!msg.error);
      applyDisabled();
    }
  });

  byId("refresh-btn").addEventListener("click", function () { send({ type: "refresh" }); });
  byId("proxy-btn").addEventListener("click", function () { send({ type: "openProxyExternal" }); });
  buildResume();
  applyDisabled();
  vscode.postMessage({ type: "ready" });
})();
</script>
</body>
</html>`;
}
