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
  details.preset-details > summary { cursor: pointer; font-size: 0.85em; font-weight: 600; text-transform: uppercase;
    letter-spacing: 0.05em; color: var(--vscode-descriptionForeground); }
  details.preset-details[open] > div { margin-top: 8px; }
  details.handoff-details { margin: 8px 0; padding-top: 6px; border-top: 1px solid var(--vscode-panel-border); }
  details.handoff-details > summary { cursor: pointer; font-size: 0.88em; color: var(--vscode-descriptionForeground); }
  details.handoff-details[open] > div { margin-top: 6px; }
  .handoff-sub-title { font-size: 0.82em; font-weight: 600; color: var(--vscode-descriptionForeground); margin-top: 4px; }
  .handoff-list { font-size: 0.9em; margin: 2px 0 6px; padding-left: 18px; }
  .scope-title { font-size: 0.8em; font-weight: 600; color: var(--vscode-descriptionForeground); margin: 6px 0 4px; }
  .sub-panel { border-top: 1px solid var(--vscode-panel-border); padding-top: 8px; margin-top: 8px; }
  .sub-panel:first-of-type { border-top: none; padding-top: 0; margin-top: 0; }
  .sub-title { font-weight: 600; font-size: 0.9em; margin-bottom: 4px; }
  button { font: inherit; cursor: pointer; border: 1px solid var(--vscode-button-border, transparent);
    background: var(--vscode-button-secondaryBackground); color: var(--vscode-button-secondaryForeground);
    padding: 3px 10px; border-radius: 4px; margin: 2px 4px 2px 0; }
  button:hover:not(:disabled) { background: var(--vscode-button-secondaryHoverBackground); }
  button.active, button.primary { background: var(--vscode-button-background); color: var(--vscode-button-foreground); }
  button:disabled { opacity: 0.5; cursor: not-allowed; }
  select { font: inherit; color: var(--vscode-dropdown-foreground, var(--vscode-input-foreground));
    background: var(--vscode-dropdown-background, var(--vscode-input-background));
    border: 1px solid var(--vscode-dropdown-border, var(--vscode-panel-border));
    border-radius: 4px; padding: 3px 6px; min-width: 220px; }
  select:disabled, input:disabled { opacity: 0.55; cursor: not-allowed; }
  .pill { display: inline-block; padding: 0 8px; border-radius: 10px; border: 1px solid var(--vscode-panel-border);
    font-size: 0.85em; margin-right: 6px; }
  .pill.ok { color: var(--vscode-testing-iconPassed, #3fb950); }
  .pill.warn { color: var(--vscode-editorWarning-foreground, #d29922); }
  .pill.err { color: var(--vscode-errorForeground, #f85149); }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(140px, 1fr)); gap: 8px; }
  .kpi { border: 1px solid var(--vscode-panel-border); border-radius: 6px; padding: 6px 10px; }
  .kpi .label { font-size: 0.8em; color: var(--vscode-descriptionForeground); }
  .kpi .value { font-size: 1.15em; font-weight: 600; font-family: var(--vscode-editor-font-family); }
  .kpi .sub { font-size: 0.78em; color: var(--vscode-descriptionForeground); }
  .row { display: flex; align-items: center; gap: 8px; padding: 4px 0; flex-wrap: wrap;
    border-top: 1px solid var(--vscode-panel-border); }
  .row:first-of-type { border-top: none; }
  .model-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin: 6px 0; }
  .model-row label { min-width: 120px; font-weight: 600; font-size: 0.9em; }
  input { font: inherit; color: var(--vscode-input-foreground); background: var(--vscode-input-background);
    border: 1px solid var(--vscode-input-border, var(--vscode-panel-border)); border-radius: 4px; padding: 3px 8px;
    width: 200px; }
  input.dur-num { width: 58px; }
  .custom-dur-row { display: flex; align-items: center; gap: 6px; margin-top: 6px; flex-wrap: wrap; }
  .hidden { display: none !important; }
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
<div id="presets" class="card">
  <details id="preset-details" class="preset-details">
    <summary id="preset-summary">Proxy Routing Preset</summary>
    <div id="preset-buttons"></div>
  </details>
</div>
<div id="handoff" class="card"></div>
<div id="roi" class="card"></div>
<div id="models" class="card"></div>
<div id="providers" class="card"></div>
<div id="resume" class="card"></div>
<script nonce="${nonce}">
(function () {
  "use strict";
  var vscode = acquireVsCodeApi();
  var PRESETS = ["max_quality", "balanced", "quota_saver"];
  var SUBS = ["cline", "antigravity", "claude", "cursor", "codex", "copilot", "local"];
  var DURATIONS = ["1h", "5h", "24h"];
  var PICKER_ROLES = [
    ["router", "Router / Fast"],
    ["coder", "Coder / Compress"],
    ["embed_model", "Embedding Model"]
  ];
  var state = {
    report: null,
    source: "cli",
    busy: false,
    provider: "",
    userPickedProvider: false,
    duration: "5h",
    useCustomDuration: false,
    customHours: 1,
    customMins: 30,
    modelsInventory: null,
    draftModels: null,
    userToggledPreset: false,
    lastAutoPresetOpen: null,
    handoffDetailsOpen: false,
    contextDetailsOpen: null
  };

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
  function resolveCaps() {
    var inv = state.modelsInventory;
    var rm = state.report && state.report.models;
    var raw = (inv && inv.capabilities) || (rm && rm.capabilities);
    var backend = (raw && raw.backend) || (inv && inv.backend) || (rm && rm.backend) || "ollama";
    return {
      backend: backend,
      can_pull: raw && typeof raw.can_pull === "boolean" ? raw.can_pull : backend === "ollama",
      can_inspect_loaded:
        raw && typeof raw.can_inspect_loaded === "boolean" ? raw.can_inspect_loaded : backend === "ollama",
      can_switch_model: raw && typeof raw.can_switch_model === "boolean" ? raw.can_switch_model : backend !== "none",
      can_switch_embed: raw && typeof raw.can_switch_embed === "boolean" ? raw.can_switch_embed : backend !== "none",
      can_embed: raw && typeof raw.can_embed === "boolean" ? raw.can_embed : true
    };
  }
  function hasEditableModels(caps) {
    return !!(caps.can_switch_model || (caps.can_switch_embed && caps.can_embed));
  }
  function hasPendingModelChanges() {
    if (!state.draftModels) return false;
    var base = (state.report && state.report.models) || (state.modelsInventory && state.modelsInventory.configured);
    if (!base) return false;
    var caps = resolveCaps();
    var chatDirty =
      caps.can_switch_model && (state.draftModels.router !== base.router || state.draftModels.coder !== base.coder);
    var embedDirty = caps.can_switch_embed && caps.can_embed && state.draftModels.embed_model !== base.embed_model;
    return !!(chatDirty || embedDirty);
  }
  function applyDisabled() {
    var caps = resolveCaps();
    var all = document.querySelectorAll("button, input, select");
    for (var i = 0; i < all.length; i++) {
      var c = all[i];
      if (c.id === "save-models-btn") {
        c.disabled = state.busy || !hasEditableModels(caps) || !hasPendingModelChanges();
        continue;
      }
      if (c.id === "scan-models-btn") {
        c.disabled = state.busy || (caps.backend === "none" && !caps.can_embed);
        continue;
      }
      c.disabled = state.busy || (c.dataset && c.dataset.needsHandoff === "1" && !hasHandoff());
      if (c.dataset && c.dataset.needsHandoff === "1" && !hasHandoff()) {
        c.title = "Run ai-wrap init in this workspace first";
      }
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
  function fmtAge(tsIso) {
    if (!tsIso || typeof tsIso !== "string") return null;
    var tsMs = Date.parse(tsIso);
    if (!isFinite(tsMs)) return null;
    var secs = Math.max(0, Math.floor((Date.now() - tsMs) / 1000));
    if (secs < 60) return secs + "s ago";
    var mins = Math.floor(secs / 60);
    if (mins < 60) return mins + "m ago";
    var hours = Math.floor(mins / 60);
    if (hours < 24) return hours + "h ago";
    return Math.floor(hours / 24) + "d ago";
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
    var details = byId("preset-details");
    var summary = byId("preset-summary");
    var container = byId("preset-buttons");
    var repo = (report.offload && report.offload.repo) || null;
    var roi = report.roi || {};
    var localProxy = repo ? (repo.local_proxy_tokens || 0) : (roi.local_tokens || 0);
    var cloudProxy = repo ? (repo.cloud_proxy_tokens || 0) : (roi.cloud_tokens || 0);
    var hasCloud = !!(report.proxy && report.proxy.has_cloud_providers);
    var proxyActive = hasCloud || localProxy > 0 || cloudProxy > 0 || state.source === "proxy";
    summary.textContent = proxyActive
      ? "Proxy Routing Preset (" + report.preset + ")"
      : "Proxy Routing Preset (" + report.preset + " — inactive when ai-wrap serve is off)";
    if (!state.userToggledPreset && details.open !== proxyActive) {
      state.lastAutoPresetOpen = proxyActive;
      details.open = proxyActive;
    }
    container.replaceChildren();
    PRESETS.forEach(function (p) {
      container.appendChild(
        button(p, function () { send({ type: "setPreset", preset: p }); }, p === report.preset ? "active" : "")
      );
    });
  }

  function renderHandoff(report) {
    var card = byId("handoff");
    card.replaceChildren();
    title(card, "Handoff");
    var h = report.handoff;
    if (!h) {
      if (report.setup !== undefined) {
        var uninitPills = el("div");
        uninitPills.appendChild(
          el("span", report.setup.shell_guard ? "pill ok" : "pill", "Shell guard: " + (report.setup.shell_guard ? "on" : "off"))
        );
        card.appendChild(uninitPills);
      }
      card.appendChild(el("div", "muted", ".ai-context/ is not initialized in this workspace."));
      card.appendChild(button("Init .ai-context/ + Cline shim", function () { send({ type: "initWorkspace" }); }, "primary"));
      return;
    }
    var line = el("div");
    var fresh = h.stale_commits > 0 ? h.stale_commits + " stale" : "fresh";
    line.appendChild(el("span", h.stale_commits > 0 ? "pill warn" : "pill ok", fresh));
    line.appendChild(el("span", "muted", "active: " + h.active_provider));
    var branchHead = [h.branch, h.head_sha].filter(Boolean).join(" @ ");
    if (branchHead) {
      line.appendChild(el("span", "muted mono", " · " + branchHead));
    }
    card.appendChild(line);
    var ss = h && h.hook_receipt && h.hook_receipt.session_start;
    var ageLabel = ss ? fmtAge(ss.ts) : null;
    var statusRow = el("div");
    if (ss && ageLabel) {
      var chars = typeof ss.injected_chars === "number" ? ss.injected_chars : 0;
      var trunc = ss.truncated === true ? " · truncated" : "";
      statusRow.appendChild(
        el("span", "pill", "Startup hook: " + (ss.format || "hook") + " (" + chars + " chars · " + ageLabel + trunc + ")")
      );
    }
    if (report.setup !== undefined) {
      statusRow.appendChild(
        el("span", report.setup.shell_guard ? "pill ok" : "pill", "Shell guard: " + (report.setup.shell_guard ? "on" : "off"))
      );
    }
    var warm = h && h.warm_context;
    if (warm) {
      if (!warm.exists) {
        statusRow.appendChild(el("span", "pill", "Warm: none"));
      } else {
        var warmCounts = warm.hot_symbols_count + " sym · " + warm.hot_symbols_chars + "c · " + warm.cached_qa_topics_count + " Q&A";
        var warmReason = warm.stale ? ((warm.head_match === false ? "head drift" : "dirty drift") + " · ") : "";
        statusRow.appendChild(
          el("span", warm.stale ? "pill warn" : "pill ok", "Warm: " + (warm.stale ? "stale" : "fresh") + " (" + warmReason + warmCounts + ")")
        );
      }
    }
    if (statusRow.childNodes.length) {
      card.appendChild(statusRow);
    }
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
    var guardrails = Array.isArray(h.guardrails) ? h.guardrails : [];
    var workingSet = Array.isArray(h.active_working_set) ? h.active_working_set : [];
    var issues = Array.isArray(h.known_issues) ? h.known_issues : [];
    if (guardrails.length || workingSet.length || issues.length) {
      var details = el("details", "handoff-details");
      details.open = !!state.handoffDetailsOpen;
      details.addEventListener("toggle", function () {
        state.handoffDetailsOpen = details.open;
      });
      details.appendChild(
        el(
          "summary",
          "",
          "Guardrails (" + guardrails.length + ") · Working set (" + workingSet.length + ") · Issues (" + issues.length + ")"
        )
      );
      var body = el("div");
      if (guardrails.length) {
        body.appendChild(el("div", "handoff-sub-title", "Guardrails"));
        var gul = el("ul", "handoff-list");
        guardrails.forEach(function (g) { gul.appendChild(el("li", "", g)); });
        body.appendChild(gul);
      }
      if (workingSet.length) {
        body.appendChild(el("div", "handoff-sub-title", "Active working set"));
        var wul = el("ul", "handoff-list");
        workingSet.forEach(function (w) {
          var li = el("li");
          li.appendChild(el("span", "mono", w.path));
          if (w.purpose) li.appendChild(document.createTextNode(" — " + w.purpose));
          wul.appendChild(li);
        });
        body.appendChild(wul);
      }
      if (issues.length) {
        body.appendChild(el("div", "handoff-sub-title", "Known issues"));
        var iul = el("ul", "handoff-list");
        issues.forEach(function (i) { iul.appendChild(el("li", "", i)); });
        body.appendChild(iul);
      }
      details.appendChild(body);
      card.appendChild(details);
    }
    card.appendChild(button("Update Handoff", function () { send({ type: "handoffUpdate" }); }));
  }

  function renderSavings(report) {
    var card = byId("roi");
    card.replaceChildren();
    title(card, "Savings & local work");
    var roi = report.roi || {};
    var repo = (report.offload && report.offload.repo) || null;
    var globalUsage = (report.offload && report.offload.global) || null;

    var kept = repo
      ? (repo.tokens_kept_out_of_cloud || 0)
      : (roi.local_tokens || 0) + (roi.compression_tokens || 0) + (roi.cache_tokens_saved || 0);
    var tier0Runs = repo ? (repo.tier0_runs || 0) : 0;
    var cacheHits = repo ? (repo.cache_hits || 0) : (roi.cache_hits || 0);
    var cacheSaved = repo ? (repo.cache_tokens_saved || 0) : (roi.cache_tokens_saved || 0);
    var localCompute = repo ? (repo.compression_local_compute_tokens || 0) : (roi.compression_tokens || 0);
    var proxyRatio = repo ? repo.proxy_offload_ratio : null;

    card.appendChild(el("div", "scope-title", "This Repo · All-Time"));
    var grid = el("div", "grid");
    grid.appendChild(kpi("Tokens Kept Out of Cloud", kept.toLocaleString()));
    grid.appendChild(kpi("Local Checks Run", String(tier0Runs)));
    grid.appendChild(kpi("Q&A Cache Hits", String(cacheHits), cacheSaved.toLocaleString() + "t saved"));
    if (proxyRatio !== null && proxyRatio !== undefined) {
      grid.appendChild(kpi("Proxy Local Ratio", Math.round(proxyRatio * 100) + "%"));
    }
    var ctx = report.context_budget;
    if (ctx) {
      var ctxWarn = ctx.warning_count > 0 ? " · " + ctx.warning_count + "w" : "";
      grid.appendChild(kpi("Context", (ctx.total_tokens || 0).toLocaleString() + "t", (ctx.utilization_pct || 0) + "%" + ctxWarn));
    }
    card.appendChild(grid);
    var byKind = repo && repo.compression_by_kind;
    if (byKind) {
      var kindOrder = ["shell", "tier0", "diff", "log"];
      var kindKeys = kindOrder.concat(Object.keys(byKind).filter(function (k) { return kindOrder.indexOf(k) === -1; }));
      var kindRow = el("div", "");
      kindRow.style.marginTop = "6px";
      kindKeys.forEach(function (k) {
        var st = byKind[k];
        if (!st) return;
        kindRow.appendChild(
          el("span", (st.runs > 0 ? "pill ok mono" : "pill mono"), k + ": " + (st.net_tokens_saved || 0).toLocaleString() + "t (" + (st.runs || 0) + ")")
        );
      });
      if (kindRow.childNodes.length) card.appendChild(kindRow);
    }
    var cacheSum = repo && repo.cache;
    if (cacheSum) {
      card.appendChild(
        el(
          "div",
          "muted mono",
          "Q&A cache: " + cacheSum.fresh_entries + " fresh · " + cacheSum.scoped_entries + " file-scoped · " + cacheSum.stale_entries + " stale (" + cacheSum.entries + " total)"
        )
      );
    }
    var computeSuffix = (kept < localCompute && (!repo || (repo.compression_net_tokens_saved || 0) === 0) && localCompute > 0)
      ? " · includes pre-v0.9 legacy runs"
      : "";
    card.appendChild(el("div", "muted", "Local model compute: " + localCompute.toLocaleString() + " tok (on-device, $0)" + computeSuffix));

    if (ctx) {
      var cDetails = Array.isArray(ctx.warning_details) ? ctx.warning_details : [];
      var cWarnings = Array.isArray(ctx.warnings) ? ctx.warnings : [];
      var cLargest = Array.isArray(ctx.largest_items) ? ctx.largest_items : [];
      if (cDetails.length || cWarnings.length || cLargest.length) {
        var warnLen = cDetails.length || cWarnings.length;
        var seenTargets = {};
        var targetList = [];
        cDetails.forEach(function (d) {
          if (d && d.target && !seenTargets[d.target]) {
            seenTargets[d.target] = true;
            targetList.push(d.target);
          }
        });
        var ctxDet = el("details", "handoff-details");
        ctxDet.id = "context-budget-details";
        ctxDet.open = state.contextDetailsOpen !== null ? !!state.contextDetailsOpen : warnLen > 0;
        ctxDet.addEventListener("toggle", function () {
          state.contextDetailsOpen = ctxDet.open;
        });
        var sumLabel = warnLen > 0
          ? "Context warnings (" + warnLen + ")" + (targetList.length ? ": " + targetList.join(", ") : "")
          : "Context footprint (top " + cLargest.length + " items)";
        ctxDet.appendChild(el("summary", "", sumLabel));
        var ctxBody = el("div");
        if (warnLen > 0) {
          ctxBody.appendChild(el("div", "handoff-sub-title", "Warnings"));
          var wul = el("ul", "handoff-list");
          if (cDetails.length) {
            cDetails.forEach(function (d) {
              var li = el("li");
              if (d.target && String(d.message || "").indexOf(d.target) === -1) {
                li.appendChild(el("span", "mono", "[" + d.target + "] "));
              }
              li.appendChild(document.createTextNode(d.message));
              wul.appendChild(li);
            });
          } else {
            cWarnings.forEach(function (w) { wul.appendChild(el("li", "", w)); });
          }
          ctxBody.appendChild(wul);
        }
        if (cLargest.length) {
          ctxBody.appendChild(el("div", "handoff-sub-title", "Largest context items"));
          var lul = el("ul", "handoff-list");
          cLargest.forEach(function (item) {
            var li = el("li");
            li.appendChild(el("span", "mono", item.name));
            li.appendChild(document.createTextNode(" — " + Number(item.tokens || 0).toLocaleString() + " tok"));
            lul.appendChild(li);
          });
          ctxBody.appendChild(lul);
        }
        ctxDet.appendChild(ctxBody);
        card.appendChild(ctxDet);
      }
    }

    var totals24 = (report.usage_summary && report.usage_summary.totals_24h) || {};
    var cloudTracked = globalUsage ? !!globalUsage.cloud_tracked : !!((totals24.total_tokens || 0) > 0);
    var cloudTokens = globalUsage ? (globalUsage.cloud_24h_tokens || 0) : (totals24.total_tokens || 0);
    var cloudCost = globalUsage ? (globalUsage.cloud_24h_cost_usd || 0) : (totals24.est_cost_usd || 0);
    var cloudSources = (globalUsage && globalUsage.cloud_sources) || totals24.sources || [];
    var cloudSuffix = cloudSources.length ? " (" + cloudSources.join(", ") + ")" : "";
    var cloudText = cloudTracked
      ? cloudTokens.toLocaleString() + " tok | $" + cloudCost.toFixed(4) + cloudSuffix
      : "Not tracked (IDE subscription)";
    card.appendChild(el("div", "scope-title", "All Repos · 24h"));
    card.appendChild(kpi("Tracked Cloud Usage", cloudText));
  }

  function buildChoices(role, inv, selectedTag) {
    var seen = {};
    var out = [];
    function push(tag) {
      var clean = tag ? String(tag).trim() : "";
      if (!clean || seen[clean]) return;
      seen[clean] = true;
      out.push(clean);
    }
    push(selectedTag);
    if (inv && inv.configured) push(inv.configured[role]);
    var pool = role === "embed_model" ? (inv && inv.embed_models) || [] : (inv && inv.chat_models) || [];
    for (var i = 0; i < pool.length; i++) push(pool[i]);
    var sugs = (inv && inv.suggestions && inv.suggestions[role]) || [];
    for (var j = 0; j < sugs.length; j++) {
      if (sugs[j].installed) push(sugs[j].tag);
    }
    return out;
  }

  function renderModels() {
    var card = byId("models");
    card.replaceChildren();
    title(card, "Local models");
    var reportModels = state.report && state.report.models;
    var inv = state.modelsInventory;
    var active = reportModels || (inv && inv.configured ? {
      active_profile: inv.active_profile,
      profile_source: inv.profile_source,
      ollama_base_url: inv.ollama_base_url,
      backend: inv.backend,
      base_url: inv.base_url,
      embed_backend: inv.embed_backend,
      embed_base_url: inv.embed_base_url,
      capabilities: inv.capabilities,
      router: inv.configured.router,
      coder: inv.configured.coder,
      heavy: inv.configured.heavy,
      embed_model: inv.configured.embed_model
    } : null);
    var caps = resolveCaps();

    if (!active) {
      card.appendChild(el("div", "muted", "Model configuration unavailable."));
    } else {
      var endpoint = (active.base_url !== undefined ? active.base_url : active.ollama_base_url) || "(disabled)";
      var profLine = el("div", "");
      profLine.appendChild(el("span", caps.backend === "none" ? "pill" : "pill ok", caps.backend));
      profLine.appendChild(
        document.createTextNode("Profile: " + active.active_profile + " (" + active.profile_source + ") · " + endpoint)
      );
      card.appendChild(profLine);
      card.appendChild(el("div", "mono", "router=" + active.router + "  coder=" + active.coder + "  embed=" + active.embed_model));
      var embBackend = active.embed_backend || (caps.can_embed ? caps.backend : "disabled");
      var embText = caps.can_embed
        ? "Embeddings: " + embBackend + (active.embed_base_url ? " (" + active.embed_base_url + ")" : "")
        : "Embeddings: disabled (exact cache only)";
      card.appendChild(el("div", "muted mono", embText));
      if (active.heavy) {
        card.appendChild(el("div", "muted mono", "heavy=" + active.heavy + " (CLI/TOML only)"));
      }
    }

    var actions = el("div");
    var scanBtn = button("Scan Installed Models", function () { send({ type: "probeModels" }); });
    scanBtn.id = "scan-models-btn";
    actions.appendChild(scanBtn);
    if (inv && hasEditableModels(caps)) {
      var saveBtn = button("Save Models", function () {
        if (!state.draftModels || !active) return;
        var payload = { type: "setModels", profile: active.active_profile };
        var count = 0;
        PICKER_ROLES.forEach(function (pair) {
          var role = pair[0];
          var canRole = role === "embed_model" ? (caps.can_switch_embed && caps.can_embed) : caps.can_switch_model;
          if (canRole && state.draftModels[role] && state.draftModels[role] !== active[role]) {
            payload[role] = state.draftModels[role];
            count += 1;
          }
        });
        if (count > 0) send(payload);
      }, "primary");
      saveBtn.id = "save-models-btn";
      actions.appendChild(saveBtn);
    }
    card.appendChild(actions);

    if (!inv) {
      applyDisabled();
      return;
    }

    if (!state.draftModels && active) {
      state.draftModels = {
        router: active.router,
        coder: active.coder,
        embed_model: active.embed_model
      };
    }
    var loadedNote = (caps.can_inspect_loaded && inv.loaded && inv.loaded.length) ? " · loaded: " + inv.loaded.join(", ") : "";
    var statusText = "";
    if (caps.backend === "none") {
      statusText = caps.can_embed ? "Deterministic-only chat (split embeddings active)" : "Deterministic-only mode (no local LLM)";
    } else if (inv.reachable) {
      statusText = caps.backend + " reachable (" + (inv.installed ? inv.installed.length : 0) + " installed" + loadedNote + ")";
    } else {
      statusText = caps.backend + " offline (" + (inv.error || "unreachable") + ")" + (caps.can_pull ? " — showing configured & pull hints" : "");
    }
    card.appendChild(el("div", "muted", statusText));

    PICKER_ROLES.forEach(function (pair) {
      var role = pair[0];
      var label = pair[1];
      var isEmbed = role === "embed_model";
      var canRole = isEmbed ? (caps.can_switch_embed && caps.can_embed) : caps.can_switch_model;
      var currentVal = state.draftModels ? state.draftModels[role] : (active ? active[role] : "");
      var row = el("div", "model-row");
      row.appendChild(el("label", "", label));
      if (!canRole) {
        var roNote = isEmbed && !caps.can_embed
          ? "Embeddings: disabled (exact cache only)"
          : (caps.backend === "none" && !isEmbed
            ? currentVal + " — disabled (backend=none)"
            : currentVal + " — Server-pinned " + (isEmbed ? "embed" : "chat") + " model — switch on server or edit [profiles.*] via CLI");
        row.appendChild(el("span", "muted mono", roNote));
        card.appendChild(row);
        return;
      }

      var sel = el("select");
      var choices = buildChoices(role, inv, currentVal);
      choices.forEach(function (tag) {
        var opt = el("option", "", tag);
        opt.value = tag;
        if (tag === currentVal) opt.selected = true;
        sel.appendChild(opt);
      });
      sel.addEventListener("change", function () {
        if (state.draftModels) state.draftModels[role] = sel.value;
        applyDisabled();
      });
      row.appendChild(sel);
      card.appendChild(row);

      if (caps.can_pull) {
        var sugs = (inv.suggestions && inv.suggestions[role]) || [];
        var missing = [];
        for (var k = 0; k < sugs.length; k++) {
          if (!sugs[k].installed) missing.push(sugs[k]);
        }
        if (missing.length) {
          var pulls = el("div");
          missing.slice(0, 2).forEach(function (s) {
            pulls.appendChild(
              button("Copy pull: " + s.pull_command, function () {
                vscode.postMessage({ type: "copyText", text: s.pull_command });
              })
            );
          });
          card.appendChild(pulls);
        }
      }
    });
    applyDisabled();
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
      var label = durs[j].textContent;
      var active = state.useCustomDuration ? (label === "Custom") : (label === state.duration);
      durs[j].classList.toggle("active", active);
    }
    var customRow = byId("custom-dur-row");
    if (customRow) {
      customRow.className = state.useCustomDuration ? "custom-dur-row" : "custom-dur-row hidden";
    }
  }

  function formatCustomDuration() {
    var hRaw = String(byId("custom-hours").value || "0").trim();
    var mRaw = String(byId("custom-mins").value || "0").trim();
    if (!/^\\d+$/.test(hRaw) || !/^\\d+$/.test(mRaw)) return null;
    var hours = parseInt(hRaw, 10);
    var mins = parseInt(mRaw, 10);
    var total = hours * 60 + mins;
    if (total < 1 || total > 10080) return null;
    var out = "";
    if (hours > 0) out += hours + "h";
    if (mins > 0) out += mins + "m";
    return out;
  }

  function buildResume() {
    var card = byId("resume");
    title(card, "Switch & cooldown controls");

    var switchSub = el("div", "sub-panel");
    switchSub.appendChild(el("div", "sub-title", "Switch IDE"));
    switchSub.appendChild(button("Sync Shims & Copy Resume Brief", function () {
      send({ type: "prepareResume" });
    }, "primary", true));
    var status = el("div", "muted");
    status.id = "resume-status";
    switchSub.appendChild(status);
    card.appendChild(switchSub);

    var cdSub = el("div", "sub-panel");
    cdSub.appendChild(el("div", "sub-title", "Mark Rate-Limited Tool (Cooldown)"));
    var chips = el("div");
    chips.id = "sub-chips";
    SUBS.forEach(function (s) {
      chips.appendChild(button(s, function () {
        state.userPickedProvider = true;
        state.provider = s;
        byId("provider-input").value = s;
        syncChips();
      }));
    });
    cdSub.appendChild(chips);
    var input = el("input");
    input.id = "provider-input";
    input.placeholder = "subscription / provider";
    input.addEventListener("input", function () {
      state.userPickedProvider = true;
      state.provider = input.value.trim().toLowerCase();
      syncChips();
    });
    cdSub.appendChild(input);
    var durs = el("span");
    durs.id = "dur-buttons";
    DURATIONS.forEach(function (d) {
      durs.appendChild(button(d, function () {
        state.useCustomDuration = false;
        state.duration = d;
        syncChips();
      }));
    });
    durs.appendChild(button("Custom", function () {
      state.useCustomDuration = true;
      syncChips();
    }));
    cdSub.appendChild(durs);
    cdSub.appendChild(button("Mark Cooldown", function () {
      if (!state.provider) { setStatus("Pick a subscription chip or enter a provider name first.", true); return; }
      var durArg = state.useCustomDuration ? formatCustomDuration() : state.duration;
      if (!durArg) { setStatus("Enter a valid cooldown duration (1m to 168h).", true); return; }
      send({ type: "markCooldown", provider: state.provider, duration: durArg });
    }));
    var customRow = el("div", "custom-dur-row hidden");
    customRow.id = "custom-dur-row";
    customRow.appendChild(el("span", "muted", "Custom duration:"));
    var hInput = el("input", "dur-num");
    hInput.id = "custom-hours";
    hInput.type = "number";
    hInput.min = "0";
    hInput.max = "168";
    hInput.value = String(state.customHours);
    customRow.appendChild(hInput);
    customRow.appendChild(el("span", "muted", "h"));
    var mInput = el("input", "dur-num");
    mInput.id = "custom-mins";
    mInput.type = "number";
    mInput.min = "0";
    mInput.max = "59";
    mInput.value = String(state.customMins);
    customRow.appendChild(mInput);
    customRow.appendChild(el("span", "muted", "m"));
    cdSub.appendChild(customRow);
    card.appendChild(cdSub);
    syncChips();
  }

  function setStatus(text, isError) {
    var s = byId("resume-status");
    if (s) {
      s.textContent = text;
      s.style.color = isError ? "var(--vscode-errorForeground)" : "";
    }
    banner(text, isError);
  }

  function renderAll(payload) {
    state.report = payload.report;
    state.source = payload.source;
    if (!state.userPickedProvider && payload.report) {
      var hr = payload.report.handoff && payload.report.handoff.hook_receipt;
      var fmt = hr && hr.session_start && hr.session_start.format;
      state.provider = (fmt ? String(fmt).trim().toLowerCase() : "") || "cline";
      var pInput = byId("provider-input");
      if (pInput) pInput.value = state.provider;
      syncChips();
    }
    renderTop(payload.report);
    renderPresets(payload.report);
    renderHandoff(payload.report);
    renderSavings(payload.report);
    renderModels();
    renderProviders(payload.report);
    applyDisabled();
  }

  byId("preset-details").addEventListener("toggle", function () {
    var details = byId("preset-details");
    if (state.lastAutoPresetOpen !== null && details.open === state.lastAutoPresetOpen) {
      state.lastAutoPresetOpen = null;
      return;
    }
    state.lastAutoPresetOpen = null;
    state.userToggledPreset = true;
  });

  window.addEventListener("message", function (event) {
    var msg = event.data || {};
    if (msg.type === "status") {
      renderAll(msg.payload);
    } else if (msg.type === "modelsInventory") {
      state.modelsInventory = msg.payload;
      var activeModels = (state.report && state.report.models) || (msg.payload && msg.payload.configured);
      if (activeModels) {
        state.draftModels = {
          router: activeModels.router,
          coder: activeModels.coder,
          embed_model: activeModels.embed_model
        };
      }
      state.busy = false;
      renderModels();
      var caps = resolveCaps();
      var scanMsg = "";
      if (caps.backend === "none") {
        scanMsg = caps.can_embed ? "Deterministic-only chat (split embeddings active)." : "Deterministic-only mode (no local LLM).";
      } else if (msg.payload && msg.payload.reachable) {
        scanMsg = "Scanned " + caps.backend + " (" + ((msg.payload.installed && msg.payload.installed.length) || 0) + " models).";
      } else {
        scanMsg = caps.backend + " offline — showing configured models" + (caps.can_pull ? " and pull hints." : ".");
      }
      banner(scanMsg, false);
      applyDisabled();
    } else if (msg.type === "notice") {
      if (msg.source !== "poll") {
        state.busy = false;
        applyDisabled();
      }
      if (msg.message) setStatus(msg.message, !!msg.error);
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
