"""Single-file local dashboard: plain HTML + vanilla JS/CSS, no build step."""

DASHBOARD_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ai-wrap dashboard</title>
<style>
  :root { color-scheme: dark; }
  body { font-family: system-ui, sans-serif; background: #0d1117; color: #e6edf3; margin: 0; padding: 24px; }
  h1 { font-size: 20px; } h2 { font-size: 14px; color: #8b949e; text-transform: uppercase; letter-spacing: .06em; }
  h3 { font-size: 12px; color: #8b949e; margin: 8px 0 4px; text-transform: uppercase; letter-spacing: .04em; }
  .row { display: flex; gap: 16px; flex-wrap: wrap; }
  .card { background: #161b22; border: 1px solid #30363d; border-radius: 8px; padding: 16px; margin-bottom: 16px; flex: 1; min-width: 240px; }
  .metric { font-size: 26px; font-weight: 600; }
  button { background: #21262d; color: #e6edf3; border: 1px solid #30363d; border-radius: 6px; padding: 6px 12px; cursor: pointer; }
  button:hover { border-color: #58a6ff; }
  button:focus-visible { outline: 2px solid #58a6ff; outline-offset: 2px; }
  button.active { background: #1f6feb; border-color: #1f6feb; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  td, th { padding: 4px 8px; text-align: left; border-bottom: 1px solid #21262d; }
  .bar { background: #21262d; border-radius: 4px; height: 8px; min-width: 120px; }
  .bar > div { background: #3fb950; height: 8px; border-radius: 4px; }
  .bar.warn > div { background: #d29922; } .bar.hot > div { background: #f85149; }
  .muted { color: #8b949e; } .mono { font-family: ui-monospace, monospace; font-size: 12px; }
  .banner { background: #3b1c1c; border: 1px solid #f85149; border-radius: 6px; padding: 8px 12px; margin-bottom: 16px; display: none; }
</style>
</head>
<body>
<main>
<h1>ai-wrap dashboard <span class="muted" id="version"></span></h1>
<div id="err-banner" class="banner" role="status" aria-live="polite"></div>
<div class="row">
  <div class="card"><h2>Routing preset</h2><div id="presets"></div>
    <p class="muted" id="handoff"></p>
    <details id="handoff-details" style="margin-top:6px;display:none"><summary id="handoff-details-summary" class="muted" style="cursor:pointer"></summary><div id="handoff-details-body" style="margin-top:6px"></div></details>
    <p class="muted" id="hook-receipt"></p>
    <p class="muted mono" id="models-info"></p></div>
  <div class="card"><h2>Savings &amp; local work</h2>
    <h3>This Repo · All-Time</h3>
    <div class="metric" id="kept-local">-</div>
    <p class="muted" id="repo-breakdown"></p>
    <p class="muted" id="local-compute"></p>
    <h3>All Repos · 24h</h3>
    <p class="muted" id="global-cloud"></p>
    <p class="muted" id="budget"></p></div>
</div>
<div class="card"><h2>Providers</h2><table id="providers"></table></div>
<div class="row">
  <div class="card"><h2>Recent requests</h2><table id="requests"></table></div>
  <div class="card"><h2>Local compression</h2><table id="compressions"></table></div>
</div>
</main>
<script nonce="__CSP_NONCE__">
const PRESETS = ["max_quality", "balanced", "quota_saver"];
const el = id => document.getElementById(id);
const esc = t => String(t ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
function formatAge(tsIso) {
  if (!tsIso || typeof tsIso !== "string") return null;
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
async function post(url, body) {
  const opts = {method: "POST"};
  if (body !== undefined) {
    opts.headers = {"content-type": "application/json"};
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(url, opts);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  await refresh();
}
function presetButtons(active) {
  el("presets").innerHTML = PRESETS.map(p =>
    `<button type="button" data-preset="${esc(p)}" aria-pressed="${p === active ? "true" : "false"}" class="${p === active ? "active" : ""}">${esc(p)}</button>`
  ).join(" ");
}
function countdown(iso) {
  if (!iso) return "";
  const s = Math.max(0, Math.round((new Date(iso) - Date.now()) / 1000));
  return s ? `${Math.floor(s / 60)}m ${s % 60}s` : "expired";
}
async function refresh() {
  if (document.hidden) return;
  const banner = el("err-banner");
  try {
    const res = await fetch("/api/status");
    if (!res.ok) throw new Error(`Status HTTP ${res.status}`);
    const s = await res.json();
    banner.style.display = "none";
    el("version").textContent = "v" + s.version;
    presetButtons(s.preset);
    const branchHead = s.handoff ? [s.handoff.branch, s.handoff.head_sha].filter(Boolean).join(" @ ") : "";
    el("handoff").textContent = s.handoff
      ? `objective: ${s.handoff.objective || "(not set)"} | provider: ${s.handoff.active_provider} | stale commits: ${s.handoff.stale_commits}${branchHead ? ` | ${branchHead}` : ""}`
      : "no .ai-context/ in this repo";
    const hd = el("handoff-details");
    const guardrails = s.handoff?.guardrails || [];
    const workingSet = s.handoff?.active_working_set || [];
    const issues = s.handoff?.known_issues || [];
    if (guardrails.length || workingSet.length || issues.length) {
      el("handoff-details-summary").textContent =
        `Guardrails (${guardrails.length}) · Working set (${workingSet.length}) · Issues (${issues.length})`;
      const sections = [];
      if (guardrails.length) {
        sections.push(`<h3>Guardrails</h3><ul style="margin:2px 0 6px;padding-left:18px">${guardrails.map(g => `<li>${esc(g)}</li>`).join("")}</ul>`);
      }
      if (workingSet.length) {
        sections.push(`<h3>Active working set</h3><ul style="margin:2px 0 6px;padding-left:18px">${workingSet.map(w => `<li><span class="mono">${esc(w.path)}</span>${w.purpose ? ` — ${esc(w.purpose)}` : ""}</li>`).join("")}</ul>`);
      }
      if (issues.length) {
        sections.push(`<h3>Known issues</h3><ul style="margin:2px 0 6px;padding-left:18px">${issues.map(i => `<li>${esc(i)}</li>`).join("")}</ul>`);
      }
      el("handoff-details-body").innerHTML = sections.join("");
      hd.style.display = "block";
    } else {
      hd.style.display = "none";
      el("handoff-details-body").innerHTML = "";
    }
    const ss = s.handoff?.hook_receipt?.session_start;
    const hookAge = formatAge(ss?.ts);
    el("hook-receipt").textContent = (ss && hookAge)
      ? `Startup hook: ${ss.format || "hook"} (${Number(ss.injected_chars || 0)} chars · ${hookAge}${ss.truncated ? " · truncated" : ""})`
      : "";
    const m = s.models;
    const embInfo = m ? (m.embed_backend ? `${m.embed_backend}${m.embed_base_url ? ` (${m.embed_base_url})` : ""}` : "same") : "";
    el("models-info").textContent = m
      ? `Runtime [${m.backend || "ollama"} · ${m.base_url || "(disabled)"} · embed=${embInfo}] (${m.active_profile} · ${m.profile_source}): router=${m.router} coder=${m.coder} embed=${m.embed_model}`
      : "";

    const roi = s.roi || {};
    const repo = s.offload?.repo;
    const kept = repo
      ? Number(repo.tokens_kept_out_of_cloud || 0)
      : Number(roi.local_tokens || 0) + Number(roi.compression_tokens || 0) + Number(roi.cache_tokens_saved || 0);
    const tier0Runs = repo ? Number(repo.tier0_runs || 0) : 0;
    const cacheHits = repo ? Number(repo.cache_hits || 0) : Number(roi.cache_hits || 0);
    const cacheSaved = repo ? Number(repo.cache_tokens_saved || 0) : Number(roi.cache_tokens_saved || 0);
    const localCompute = repo ? Number(repo.compression_local_compute_tokens || 0) : Number(roi.compression_tokens || 0);
    const proxyRatio = repo ? repo.proxy_offload_ratio : null;

    el("kept-local").textContent = `${kept.toLocaleString()} kept out of cloud`;
    const parts = [
      `Local Checks Run: ${tier0Runs}`,
      `Q&A Cache Hits: ${cacheHits} (${cacheSaved.toLocaleString()}t saved)`
    ];
    if (proxyRatio !== null && proxyRatio !== undefined) {
      parts.push(`Proxy Local Ratio: ${Math.round(proxyRatio * 100)}%`);
    }
    el("repo-breakdown").textContent = parts.join(" | ");
    el("local-compute").textContent = `Local model compute: ${localCompute.toLocaleString()} tok (on-device, $0)`;

    const u24 = s.usage_summary?.totals_24h;
    const globalUsage = s.offload?.global;
    const cloudTracked = globalUsage ? !!globalUsage.cloud_tracked : !!((u24?.total_tokens || 0) > 0);
    const cloudTokens = globalUsage ? Number(globalUsage.cloud_24h_tokens || 0) : Number(u24?.total_tokens || 0);
    const cloudCost = globalUsage ? Number(globalUsage.cloud_24h_cost_usd || 0) : Number(u24?.est_cost_usd || 0);
    const cloudSources = globalUsage?.cloud_sources || u24?.sources || [];
    const srcText = cloudSources.length ? ` (${cloudSources.join(", ")})` : "";
    el("global-cloud").textContent = cloudTracked
      ? `Tracked Cloud Usage: ${cloudTokens.toLocaleString()} tok | $${cloudCost.toFixed(4)}${srcText}`
      : "Tracked Cloud Usage: Not tracked (IDE subscription)";

    const ctx = s.context_budget;
    el("budget").textContent =
      (ctx ? `Context budget: ${Number(ctx.total_tokens || 0).toLocaleString()} tok (${ctx.utilization_pct}%)` : "") +
      (s.usage_summary?.runaway_alerts ? ` | alerts: ${s.usage_summary.runaway_alerts}` : "");

    el("providers").innerHTML = "<thead><tr><th scope='col'>provider</th><th scope='col'>model</th><th scope='col'>quota (60 min)</th><th scope='col'>cooldown</th><th scope='col'></th></tr></thead><tbody>" +
      Object.entries(s.providers).map(([name, p]) => {
        const pct = Math.min(100, Math.max(0, Math.round(Number(p.usage_ratio || 0) * 100)));
        const cls = pct >= 85 ? "hot" : pct >= 60 ? "warn" : "";
        return `<tr><td class="mono">${esc(name)}</td><td class="mono">${esc(p.model)}</td>` +
          `<td><div class="bar ${cls}" role="progressbar" aria-label="${esc(name)} quota" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${pct}"><div style="width:${pct}%"></div></div><span class="muted">${pct}%</span></td>` +
          `<td class="mono">${esc(countdown(p.cooldown_until))}</td>` +
          `<td>${p.cooldown_until ? `<button type="button" data-provider="${esc(name)}">clear</button>` : ""}</td></tr>`;
      }).join("") + "</tbody>";
    el("requests").innerHTML = "<tbody>" + (s.recent.requests.map(r =>
      `<tr><td class="mono">${esc(r.provider)}</td><td>${esc(r.status)}</td>` +
      `<td class="muted">${esc(r.route_reason)}${r.failover_from ? " (from " + esc(r.failover_from) + ")" : ""}</td>` +
      `<td class="mono">${Number(r.prompt_tokens || 0) + Number(r.completion_tokens || 0)} tok</td></tr>`).join("") || "<tr><td class='muted'>none yet</td></tr>") + "</tbody>";
    el("compressions").innerHTML = "<tbody>" + (s.recent.compressions.map(c => {
      const rawEst = Number(c.raw_est_tokens || 0);
      const tokCell = rawEst > 0
        ? `${rawEst} -> ${Number(c.emitted_est_tokens || 0)}t (saved ${Number(c.net_tokens_saved || 0)}t)`
        : `${Number(c.prompt_tokens || 0) + Number(c.eval_tokens || 0)} tok`;
      const detailCell = rawEst > 0 && c.mode
        ? `${esc(c.mode)} · ${esc(c.fidelity_status || "")} | ${(Number(c.total_ms || 0) / 1000).toFixed(1)}s`
        : `ttft ${(Number(c.ttft_ms || 0) / 1000).toFixed(1)}s | ${(Number(c.total_ms || 0) / 1000).toFixed(1)}s | ${esc(c.status)}`;
      return `<tr><td class="mono">${esc(c.kind)}</td><td class="mono">${esc(tokCell)}</td><td class="muted">${detailCell}</td></tr>`;
    }).join("") || "<tr><td class='muted'>none yet</td></tr>") + "</tbody>";
  } catch (err) {
    banner.textContent = `Dashboard poll error: ${err.message || err}`;
    banner.style.display = "block";
  }
}
el("presets").addEventListener("click", ev => {
  const btn = ev.target.closest("button[data-preset]");
  if (btn) post("/api/preset", {preset: btn.dataset.preset}).catch(() => {});
});
el("providers").addEventListener("click", ev => {
  const btn = ev.target.closest("button[data-provider]");
  if (btn) post(`/api/cooldowns/${encodeURIComponent(btn.dataset.provider)}/clear`).catch(() => {});
});
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
refresh();
setInterval(refresh, 2000);
</script>
</body>
</html>
"""
