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
    <p class="muted" id="handoff"></p></div>
  <div class="card"><h2>Local offload</h2><div class="metric" id="offload">-</div>
    <p class="muted" id="roi"></p>
    <p class="muted" id="budget"></p></div>
</div>
<div class="card"><h2>Providers</h2><table id="providers"></table></div>
<div class="row">
  <div class="card"><h2>Recent requests</h2><table id="requests"></table></div>
  <div class="card"><h2>Local compression</h2><table id="compressions"></table></div>
</div>
</main>
<script>
const PRESETS = ["max_quality", "balanced", "quota_saver"];
const el = id => document.getElementById(id);
const esc = t => String(t ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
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
    el("handoff").textContent = s.handoff
      ? `objective: ${s.handoff.objective || "(not set)"} | provider: ${s.handoff.active_provider} | stale commits: ${s.handoff.stale_commits}`
      : "no .ai-context/ in this repo";
    el("offload").textContent = Math.round(s.roi.offload_ratio * 100) + "%";
    el("roi").textContent = `${s.roi.local_tokens.toLocaleString()} local + ${s.roi.compression_tokens.toLocaleString()} compression tokens | est. $${s.roi.est_cost_saved_usd} saved`;
    const u24 = s.usage_summary?.totals_24h;
    const ctx = s.context_budget;
    el("budget").textContent = (u24 ? `24h: ${u24.total_tokens.toLocaleString()} tok ($${u24.est_cost_usd.toFixed(4)})` : "") +
      (ctx ? ` | ctx: ${ctx.total_tokens.toLocaleString()} tok (${ctx.utilization_pct}%)` : "") +
      (s.usage_summary?.runaway_alerts ? ` | alerts: ${s.usage_summary.runaway_alerts}` : "");
    el("providers").innerHTML = "<thead><tr><th scope='col'>provider</th><th scope='col'>model</th><th scope='col'>quota (60 min)</th><th scope='col'>cooldown</th><th scope='col'></th></tr></thead><tbody>" +
      Object.entries(s.providers).map(([name, p]) => {
        const pct = Math.min(100, Math.max(0, Math.round(p.usage_ratio * 100)));
        const cls = pct >= 85 ? "hot" : pct >= 60 ? "warn" : "";
        return `<tr><td class="mono">${esc(name)}</td><td class="mono">${esc(p.model)}</td>` +
          `<td><div class="bar ${cls}" role="progressbar" aria-label="${esc(name)} quota" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${pct}"><div style="width:${pct}%"></div></div><span class="muted">${pct}%</span></td>` +
          `<td class="mono">${esc(countdown(p.cooldown_until))}</td>` +
          `<td>${p.cooldown_until ? `<button type="button" data-provider="${esc(name)}">clear</button>` : ""}</td></tr>`;
      }).join("") + "</tbody>";
    el("requests").innerHTML = "<tbody>" + (s.recent.requests.map(r =>
      `<tr><td class="mono">${esc(r.provider)}</td><td>${esc(r.status)}</td>` +
      `<td class="muted">${esc(r.route_reason)}${r.failover_from ? " (from " + esc(r.failover_from) + ")" : ""}</td>` +
      `<td class="mono">${r.prompt_tokens + r.completion_tokens} tok</td></tr>`).join("") || "<tr><td class='muted'>none yet</td></tr>") + "</tbody>";
    el("compressions").innerHTML = "<tbody>" + (s.recent.compressions.map(c =>
      `<tr><td class="mono">${esc(c.kind)}</td><td class="mono">${c.prompt_tokens + c.eval_tokens} tok</td>` +
      `<td class="muted">ttft ${(c.ttft_ms / 1000).toFixed(1)}s | ${(c.total_ms / 1000).toFixed(1)}s | ${esc(c.status)}</td></tr>`
    ).join("") || "<tr><td class='muted'>none yet</td></tr>") + "</tbody>";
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
