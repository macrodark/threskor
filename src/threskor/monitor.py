"""Local visual monitor for the human who supervises Threskor.

A small web server from the Python standard library, bound to the loopback address only.
It shows every application in real time with its status, storage location mode, server copy
status and usage statistics. By default it is strictly read only (GET and HEAD only).
When started with allow_setup=True on 127.0.0.1, it also enables a CSRF protected local setup
panel for choosing Mac, Server or Dual mode and filling provider fields manually or via API.
Secrets are never returned to the browser.
"""

import hmac
import html
import json
import os
import secrets
import socket
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__, monitor_stats, monitor_strings, storage_catalog, storage_sync

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
LOOPBACK = ("127.0.0.1", "::1", "localhost")

STATE_COLORS = {
    "verified": "#8aa0b8", "uploaded": "#5aa9e6", "processing": "#f2c14e", "processed": "#7cc6fe",
    "canary": "#f29e4c", "canary_passed": "#6fcf97", "canary_failed": "#eb5757", "fleet": "#27ae60",
    "rolled_back": "#bb6bd9", "expired": "#9b9b9b", "failed": "#c0392b",
}

MODE_COLORS = {"mac": "#58a6ff", "server": "#d29922", "dual": "#3fb950"}


def assets_dir() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.normpath(os.path.join(here, "..", "..", "assets"))


def logo_path() -> str | None:
    for name in ("threskor-logo.jpg", "logo.jpg"):
        p = os.path.join(assets_dir(), name)
        if os.path.isfile(p):
            return p
    return None


PAGE = r"""<!doctype html>
<html lang="__LANG__">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
:root{--bg:#0d1117;--card:#161b22;--line:#2a313c;--txt:#e6edf3;--muted:#8b949e;--accent:#58a6ff;--ok:#3fb950;--warn:#d29922;--err:#f85149}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--txt);font:15px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Helvetica,Arial,sans-serif}
header{display:flex;align-items:center;gap:16px;padding:18px 28px;border-bottom:1px solid var(--line);background:#0b0f14;flex-wrap:wrap}
header img{height:52px;border-radius:10px}
header h1{margin:0;font-size:22px}
header p{margin:2px 0 0;color:var(--muted);font-size:13px}
.nav{display:flex;gap:8px;margin-left:16px}
.nav button{background:var(--card);color:var(--txt);border:1px solid var(--line);border-radius:8px;padding:7px 14px;cursor:pointer;font-size:13px}
.nav button.active,.nav button:hover{border-color:var(--accent);color:var(--accent)}
.live{margin-left:auto;display:flex;align-items:center;gap:8px;color:var(--muted);font-size:13px}
.dot{width:10px;height:10px;border-radius:50%;background:#27ae60;box-shadow:0 0 8px #27ae60;animation:pulse 1.6s infinite}
.dot.off{background:#c0392b;box-shadow:none;animation:none}
@keyframes pulse{0%,100%{opacity:1}50%{opacity:.35}}
main{padding:22px 28px;max-width:1400px;margin:auto}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:14px;margin-bottom:22px}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 16px}
.kpi b{display:block;font-size:28px}
.kpi span{color:var(--muted);font-size:13px}
h2{font-size:17px;margin:18px 0 10px}
.hint{color:var(--muted);font-size:13px;margin-bottom:12px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:16px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px;cursor:pointer;transition:border-color .15s,transform .15s}
.card:hover{border-color:var(--accent);transform:translateY(-2px)}
.card h3{margin:0;font-size:16px;word-break:break-all}
.card .sub{color:var(--muted);font-size:12px;margin-bottom:10px}
.pill{display:inline-block;padding:2px 10px;border-radius:999px;font-size:12px;color:#0d1117;font-weight:600}
.badge{display:inline-block;padding:2px 9px;border-radius:999px;font-size:11px;border:1px solid var(--line);color:var(--txt);background:#0d1117}
.row{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:6px;margin-top:12px}
.stats div{background:#0d1117;border-radius:8px;padding:6px;text-align:center}
.stats b{display:block;font-size:17px}
.stats span{font-size:11px;color:var(--muted)}
.bar{display:flex;height:10px;border-radius:6px;overflow:hidden;background:#0d1117;margin-top:10px}
.legend{display:flex;flex-wrap:wrap;gap:8px;font-size:11px;color:var(--muted);margin-top:6px}
.legend i{display:inline-block;width:9px;height:9px;border-radius:2px;margin-right:4px}
.back{color:var(--accent);cursor:pointer;background:none;border:none;font-size:14px;padding:0;margin-bottom:10px}
.panel{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px;margin-bottom:16px}
.two{display:grid;grid-template-columns:repeat(auto-fit,minmax(380px,1fr));gap:16px}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--muted);font-weight:500}
code{font-size:12px;color:#c9d1d9;word-break:break-all}
.build{border:1px solid var(--line);border-radius:10px;padding:10px;margin-bottom:10px}
.steps{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}
.step{font-size:11px;border:1px solid var(--line);border-radius:8px;padding:3px 8px}
.muted{color:var(--muted)}
.choice-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:12px;margin:10px 0 18px}
.choice{background:#0d1117;border:2px solid var(--line);border-radius:12px;padding:12px;cursor:pointer}
.choice.sel{border-color:var(--accent);background:#122033}
.choice b{display:block;font-size:14px;margin-bottom:4px}
.choice span{font-size:12px;color:var(--muted)}
.field{margin-bottom:14px}
.field label{display:block;font-size:13px;font-weight:600;margin-bottom:4px}
.field input,.field select{width:100%;max-width:520px;background:#0d1117;color:var(--txt);border:1px solid var(--line);border-radius:8px;padding:8px 10px;font-size:14px}
.field .fhint{font-size:12px;color:var(--muted);margin-top:4px}
.btn{background:var(--accent);color:#0d1117;border:none;border-radius:8px;padding:9px 16px;font-weight:600;cursor:pointer;font-size:14px}
.btn.sec{background:#21262d;color:var(--txt);border:1px solid var(--line)}
.btn:disabled{opacity:.5;cursor:not-allowed}
.notice{padding:10px 14px;border-radius:10px;margin:10px 0;font-size:13px;border:1px solid var(--line);background:#0d1117}
.notice.ok{border-color:var(--ok);color:var(--ok)}
.notice.err{border-color:var(--err);color:var(--err)}
svg text{fill:#8b949e;font-size:11px}
</style>
</head>
<body>
<header>
__LOGO__
<div><h1>__TITLE__</h1><p>__SUBTITLE__</p><p>__PRIVACY__</p></div>
<div class="nav">
  <button id="navApps" class="active">__NAV_APPS__</button>
  <button id="navSetup">__NAV_SETUP__</button>
  <a id="navSettings" href="/settings" style="color:#58a6ff;align-self:center;font-size:13px">Settings</a>
</div>
<div class="live"><span id="dot" class="dot"></span><span id="livetxt"></span><span id="updated"></span><span>v__VERSION__</span></div>
</header>
<main id="main"></main>
<script>
const T = __STRINGS__;
const COLORS = __COLORS__;
const MODE_COLORS = __MODE_COLORS__;
const STATES = __STATE_LABELS__;
const ALLOW_SETUP = __ALLOW_SETUP__;
const CSRF = __CSRF__;
const CATALOG = __CATALOG__;
let current = null;
let viewMode = "apps";
let setupState = {bundle_id: "", mode: "mac", provider: "cloudflare", fields: {}, secrets_present: {}, message: "", isError: false};
const esc = s => String(s === undefined || s === null ? "" : s).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const st = s => STATES[s] || String(s || "").replace(/_/g, " ");
const pill = s => s ? '<span class="pill" style="background:' + (COLORS[s] || "#8aa0b8") + '">' + esc(st(s)) + '</span>' : '<span class="muted">' + esc(T.none) + '</span>';
const when = s => s ? esc(s.replace("T", " ").replace("Z", " UTC")) : esc(T.never);
const modeLabel = m => T["mode_" + m] || m || "mac";
const syncLabel = s => T["sync_" + s] || s || "";
const providerLabel = p => {
  const found = (CATALOG.providers || []).find(x => x.id === p);
  return found ? found.name : (p || T.none);
};

function modeBadge(m, prov, syncSt, retries){
  const col = MODE_COLORS[m] || "#58a6ff";
  let out = '<span class="pill" style="background:' + col + '">' + esc(modeLabel(m || "mac")) + '</span>';
  if (prov && m !== "mac") out += ' <span class="badge">' + esc(providerLabel(prov)) + '</span>';
  if (syncSt && m !== "mac") out += ' <span class="badge">' + esc(syncLabel(syncSt)) + (retries ? ' (' + retries + ')' : '') + '</span>';
  return out;
}

function stateBar(states){
  const total = Object.values(states || {}).reduce((a, b) => a + b, 0);
  if (!total) return '<div class="bar"></div>';
  let bar = '<div class="bar">', legend = '<div class="legend">';
  for (const [k, v] of Object.entries(states)) {
    if (!v) continue;
    bar += '<div title="' + esc(st(k)) + '" style="width:' + (100 * v / total) + '%;background:' + (COLORS[k] || "#8aa0b8") + '"></div>';
    legend += '<span><i style="background:' + (COLORS[k] || "#8aa0b8") + '"></i>' + esc(st(k)) + ' ' + v + '</span>';
  }
  return bar + '</div>' + legend + '</div>';
}

function kpi(v, label){ return '<div class="kpi"><b>' + esc(v) + '</b><span>' + esc(label) + '</span></div>'; }

function barsSvg(items, keyLabel, keyValue, color){
  const w = 560, h = 190, pad = 28;
  const max = Math.max(1, ...items.map(i => i[keyValue]));
  const bw = (w - pad * 2) / Math.max(1, items.length);
  let s = '<svg viewBox="0 0 ' + w + ' ' + h + '" width="100%" height="' + h + '">';
  s += '<line x1="' + pad + '" y1="' + (h - pad) + '" x2="' + (w - pad) + '" y2="' + (h - pad) + '" stroke="#2a313c"/>';
  items.forEach((it, i) => {
    const bh = (h - pad * 2) * it[keyValue] / max;
    const x = pad + i * bw + bw * 0.15, y = h - pad - bh;
    s += '<rect x="' + x + '" y="' + y + '" width="' + (bw * 0.7) + '" height="' + bh + '" rx="3" fill="' + (color || "#58a6ff") + '"><title>' + esc(it[keyLabel]) + ': ' + it[keyValue] + '</title></rect>';
    if (it[keyValue]) s += '<text x="' + (x + bw * 0.35) + '" y="' + (y - 4) + '" text-anchor="middle">' + it[keyValue] + '</text>';
    if (items.length <= 16 || i % 2 === 0) s += '<text x="' + (x + bw * 0.35) + '" y="' + (h - pad + 14) + '" text-anchor="middle">' + esc(String(it[keyLabel]).slice(5)) + '</text>';
  });
  return s + '</svg>';
}

function hbarsSvg(obj){
  const entries = Object.entries(obj || {}).filter(e => e[1] > 0);
  if (!entries.length) return '<p class="muted">' + esc(T.none) + '</p>';
  const max = Math.max(1, ...entries.map(e => e[1]));
  const w = 520, row = 26, h = entries.length * row + 12;
  let s = '<svg viewBox="0 0 ' + w + ' ' + h + '" width="100%" height="' + h + '">';
  entries.forEach(([k, v], i) => {
    const y = i * row + 6, bw = (w - 190) * v / max;
    s += '<text x="0" y="' + (y + 14) + '">' + esc(st(k)) + '</text>';
    s += '<rect x="135" y="' + (y + 2) + '" width="' + bw + '" height="16" rx="4" fill="' + (COLORS[k] || "#58a6ff") + '"/>';
    s += '<text x="' + (142 + bw) + '" y="' + (y + 14) + '">' + v + '</text>';
  });
  return s + '</svg>';
}

function renderOverview(data){
  const t = data.totals || {};
  let out = '<div class="kpis">' +
    kpi(t.applications || 0, T.applications) +
    kpi(t.builds || 0, T.builds) +
    kpi(t.releases || 0, T.releases) +
    kpi(t.rollbacks || 0, T.rollbacks) +
    kpi(t.failures || 0, T.failures) +
    kpi(data.inbox_workers || 4, T.workers) +
    kpi((data.xcode && data.xcode.available) ? T.xcode_ready : T.xcode_unavailable, T.xcode_status) +
    kpi((data.testers && data.testers.testers_count) || 0, T.testers_count) +
    '</div>';
  out += '<h2>' + esc(T.overview) + '</h2><p class="hint">' + esc(T.click_hint) + '</p>';
  if (!data.applications || !data.applications.length) {
    out += '<div class="panel">' + esc(T.no_apps) + '</div>';
  } else {
    out += '<div class="grid">';
    for (const a of data.applications) {
      out += '<div class="card" data-app="' + esc(a.bundle_id) + '">' +
        '<h3>' + esc(a.name || a.bundle_id) + '</h3>' +
        '<div class="sub">' + esc(a.bundle_id) + '</div>' +
        '<div class="row">' + pill(a.current_state) + ' ' + modeBadge(a.storage_mode, a.storage_provider, a.storage_sync_state, a.storage_pending_retries) + '</div>' +
        '<div class="stats">' +
        '<div><b>' + esc(a.builds) + '</b><span>' + esc(T.builds) + '</span></div>' +
        '<div><b>' + esc(a.releases) + '</b><span>' + esc(T.releases) + '</span></div>' +
        '<div><b>' + esc(a.rollbacks) + '</b><span>' + esc(T.rollbacks) + '</span></div>' +
        '<div><b>' + esc(a.failures) + '</b><span>' + esc(T.failures) + '</span></div>' +
        '</div>' + stateBar(a.states) +
        '<div class="sub" style="margin-top:10px">' + esc(T.last_activity) + ': ' + when(a.last_activity) + '</div>' +
        '</div>';
    }
    out += '</div>';
  }
  document.getElementById("main").innerHTML = out;
  document.querySelectorAll("[data-app]").forEach(el => {
    el.onclick = () => { current = el.getAttribute("data-app"); viewMode = "apps"; refresh(); };
  });
}

function renderDetail(d){
  const s = d.summary || {};
  const stg = d.storage || {mode: "mac", provider: "", sync_state: "local_only", pending_retries: 0, fields: {}, secrets_present: {}};
  let out = '<button class="back" id="back">&larr; ' + esc(T.back) + '</button>';
  out += '<div class="row"><h2 style="margin:0">' + esc(s.name || s.bundle_id) + '</h2>' + pill(s.current_state) + ' ' + modeBadge(stg.mode, stg.provider, stg.sync_state, stg.pending_retries) + '</div>';
  out += '<p class="hint">' + esc(s.bundle_id) + ' &middot; ' + esc(T.last_activity) + ': ' + when(s.last_activity) + '</p>';
  out += '<div class="kpis">' +
    kpi(s.builds || 0, T.builds) +
    kpi(s.deliveries || 0, T.deliveries) +
    kpi(s.canary_assigned || 0, T.canary_assigned) +
    kpi(s.canary_passed || 0, T.canary_passed) +
    kpi(s.canary_failed || 0, T.canary_failed) +
    kpi(s.releases || 0, T.releases) +
    kpi(s.rollbacks || 0, T.rollbacks) +
    kpi(stg.pending_retries || 0, T.storage_retries) +
    '</div>';

  out += '<div class="two">' +
    '<div class="panel"><h2>' + esc(T.storage) + '</h2><table>' +
    '<tr><th>' + esc(T.storage_mode) + '</th><td>' + esc(modeLabel(stg.mode)) + '</td></tr>' +
    '<tr><th>' + esc(T.storage_provider) + '</th><td>' + esc(stg.mode === "mac" ? T.none : providerLabel(stg.provider)) + '</td></tr>' +
    '<tr><th>' + esc(T.storage_sync) + '</th><td>' + esc(syncLabel(stg.sync_state)) + '</td></tr>' +
    '<tr><th>' + esc(T.storage_retries) + '</th><td>' + esc(stg.pending_retries || 0) + '</td></tr>' +
    '</table><p style="margin-top:12px"><button class="btn sec" id="editStorage">' + esc(T.storage_setup) + '</button></p></div>' +
    '<div class="panel"><h2>' + esc(T.settings) + '</h2><table>' +
    '<tr><th>' + esc(T.app_id) + '</th><td><code>' + esc((d.settings || {}).app_id || T.none) + '</code></td></tr>' +
    '<tr><th>' + esc(T.canary_group) + '</th><td>' + esc((d.settings || {}).canary_group) + '</td></tr>' +
    '<tr><th>' + esc(T.fleet_group) + '</th><td>' + esc((d.settings || {}).fleet_group) + '</td></tr>' +
    '<tr><th>' + esc(T.platform) + '</th><td>' + esc((d.settings || {}).platform) + '</td></tr>' +
    '</table></div></div>';

  out += '<div class="two">' +
    '<div class="panel"><h2>' + esc(T.activity_time) + '</h2>' + barsSvg(d.activity_over_time || [], "day", "events", "#58a6ff") + '</div>' +
    '<div class="panel"><h2>' + esc(T.transitions) + '</h2>' + hbarsSvg(d.transitions) + '</div>' +
    '</div>';

  out += '<div class="panel"><h2>' + esc(T.history) + '</h2>';
  for (const b of (d.builds || [])) {
    out += '<div class="build"><div class="row"><b>' + esc(T.version) + ' ' + esc(b.version) + ' &middot; ' + esc(T.build) + ' ' + esc(b.build) + '</b>' + pill(b.state) + '</div>' +
      '<div class="sub">' + esc(T.checksum) + ': <code>' + esc(b.ipa_sha256) + '</code></div><div class="steps">';
    for (const h of (b.history || [])) {
      out += '<span class="step">' + esc(st(h.state)) + ' &middot; ' + when(h.at) + '</span>';
    }
    out += '</div></div>';
  }
  out += '</div>';

  document.getElementById("main").innerHTML = out;
  document.getElementById("back").onclick = () => { current = null; refresh(); };
  document.getElementById("editStorage").onclick = () => openSetupFor(s.bundle_id, stg);
}

function openSetupFor(bundle, stg){
  viewMode = "setup";
  updateNav();
  setupState.bundle_id = bundle || setupState.bundle_id || "";
  if (stg) {
    setupState.mode = stg.mode || "mac";
    setupState.provider = stg.provider || "cloudflare";
    setupState.fields = Object.assign({}, stg.fields || {});
    setupState.secrets_present = Object.assign({}, stg.secrets_present || {});
  }
  setupState.message = "";
  setupState.isError = false;
  renderSetup();
}

function renderSetup(){
  let out = '<div class="panel"><h2>' + esc(T.storage_setup_title) + '</h2><p class="hint">' + esc(T.storage_setup_sub) + '</p>';
  if (!ALLOW_SETUP) {
    out += '<div class="notice">' + esc(T.storage_readonly_note) + '</div>';
  }
  if (setupState.message) {
    out += '<div class="notice ' + (setupState.isError ? 'err' : 'ok') + '">' + esc(setupState.message) + '</div>';
  }
  out += '<div class="field"><label>' + esc(T.step_app) + '</label>' +
    '<input id="sBundle" placeholder="com.example.app" value="' + esc(setupState.bundle_id) + '"></div>';

  out += '<label style="font-weight:600;font-size:13px">' + esc(T.step_mode) + '</label><div class="choice-grid">';
  for (const m of (CATALOG.modes || [])) {
    out += '<div class="choice' + (setupState.mode === m.id ? ' sel' : '') + '" data-mode="' + esc(m.id) + '">' +
      '<b>' + esc(m.name) + '</b><span>' + esc(m.summary) + '</span></div>';
  }
  out += '</div>';

  if (setupState.mode !== "mac") {
    out += '<label style="font-weight:600;font-size:13px">' + esc(T.step_provider) + '</label><div class="choice-grid">';
    for (const p of (CATALOG.providers || [])) {
      out += '<div class="choice' + (setupState.provider === p.id ? ' sel' : '') + '" data-prov="' + esc(p.id) + '">' +
        '<b>' + esc(p.name) + '</b><span>' + esc(p.summary) + '</span></div>';
    }
    out += '</div>';

    const provSpec = (CATALOG.providers || []).find(p => p.id === setupState.provider);
    if (provSpec) {
      out += '<h2>' + esc(T.step_fields) + ': ' + esc(provSpec.name) + '</h2>';
      for (const f of provSpec.fields) {
        const val = f.secret ? "" : (setupState.fields[f.key] || "");
        const badge = f.secret ? (' <span class="badge">' + esc(setupState.secrets_present[f.key] ? T.secret_saved : T.secret_missing) + '</span>') : '';
        out += '<div class="field"><label>' + esc(f.label) + badge + '</label>' +
          '<input data-fkey="' + esc(f.key) + '" data-secret="' + (f.secret ? "1" : "0") + '" type="' + (f.secret ? "password" : "text") + '" placeholder="' + esc(f.example || "") + '" value="' + esc(val) + '">' +
          '<div class="fhint">' + esc(f.hint) + '</div></div>';
      }
    }
  }

  out += '<div class="row" style="margin-top:16px">' +
    '<button class="btn" id="btnSave"' + (ALLOW_SETUP ? '' : ' disabled') + '>' + esc(T.save_manual) + '</button>';
  if (setupState.mode !== "mac") {
    out += '<button class="btn sec" id="btnAuto"' + (ALLOW_SETUP ? '' : ' disabled') + '>' + esc(T.autofill_btn) + '</button>';
  }
  out += '</div></div>';
  document.getElementById("main").innerHTML = out;

  document.getElementById("sBundle").oninput = e => { setupState.bundle_id = e.target.value.trim(); };
  document.querySelectorAll("[data-mode]").forEach(el => {
    el.onclick = () => { setupState.mode = el.getAttribute("data-mode"); renderSetup(); };
  });
  document.querySelectorAll("[data-prov]").forEach(el => {
    el.onclick = () => { setupState.provider = el.getAttribute("data-prov"); setupState.fields = {}; setupState.secrets_present = {}; renderSetup(); };
  });

  function collectForm(){
    const fields = {}, secrets = {};
    document.querySelectorAll("[data-fkey]").forEach(inp => {
      const k = inp.getAttribute("data-fkey");
      const v = inp.value.trim();
      if (inp.getAttribute("data-secret") === "1") {
        if (v) secrets[k] = v;
      } else {
        fields[k] = v;
      }
    });
    return {bundle_id: setupState.bundle_id, mode: setupState.mode, provider: setupState.mode === "mac" ? "" : setupState.provider, fields, secrets};
  }

  const btnSave = document.getElementById("btnSave");
  if (btnSave && ALLOW_SETUP) {
    btnSave.onclick = async () => {
      const payload = collectForm();
      try {
        const r = await fetch("/api/storage/save", {
          method: "POST",
          headers: {"Content-Type": "application/json", "X-Threskor-Token": CSRF},
          body: JSON.stringify(payload),
        });
        const j = await r.json();
        if (!r.ok) throw new Error(j.error || "save failed");
        setupState.fields = Object.assign({}, (j.storage && j.storage.fields) || {});
        setupState.secrets_present = Object.assign({}, (j.storage && j.storage.secrets_present) || {});
        setupState.message = T.saved_ok;
        setupState.isError = false;
      } catch (err) {
        setupState.message = String(err.message || err);
        setupState.isError = true;
      }
      renderSetup();
    };
  }

  const btnAuto = document.getElementById("btnAuto");
  if (btnAuto && ALLOW_SETUP) {
    btnAuto.onclick = async () => {
      const payload = collectForm();
      try {
        const r1 = await fetch("/api/storage/save", {
          method: "POST",
          headers: {"Content-Type": "application/json", "X-Threskor-Token": CSRF},
          body: JSON.stringify(payload),
        });
        const j1 = await r1.json();
        if (!r1.ok) throw new Error(j1.error || "save failed");
        const r2 = await fetch("/api/storage/autofill", {
          method: "POST",
          headers: {"Content-Type": "application/json", "X-Threskor-Token": CSRF},
          body: JSON.stringify({bundle_id: payload.bundle_id}),
        });
        const j2 = await r2.json();
        if (!r2.ok) throw new Error(j2.error || "autofill failed");
        setupState.fields = Object.assign({}, (j2.storage && j2.storage.fields) || {});
        setupState.secrets_present = Object.assign({}, (j2.storage && j2.storage.secrets_present) || {});
        setupState.message = Object.keys(j2.discovered || {}).length ? T.autofill_ok : T.autofill_none;
        setupState.isError = false;
      } catch (err) {
        setupState.message = String(err.message || err);
        setupState.isError = true;
      }
      renderSetup();
    };
  }
}

function updateNav(){
  document.getElementById("navApps").className = viewMode === "apps" ? "active" : "";
  document.getElementById("navSetup").className = viewMode === "setup" ? "active" : "";
}
document.getElementById("navApps").onclick = () => { viewMode = "apps"; updateNav(); refresh(); };
document.getElementById("navSetup").onclick = () => { viewMode = "setup"; updateNav(); renderSetup(); };

async function refresh(){
  if (viewMode === "setup") return;
  try {
    const url = current ? ("/api/app?bundle_id=" + encodeURIComponent(current)) : "/api/overview";
    const r = await fetch(url, {cache: "no-store"});
    if (!r.ok) throw new Error("http " + r.status);
    const data = await r.json();
    document.getElementById("dot").className = "dot";
    document.getElementById("livetxt").textContent = T.live;
    document.getElementById("updated").textContent = T.updated + ": " + new Date().toLocaleTimeString();
    if (current) renderDetail(data); else renderOverview(data);
  } catch (e) {
    document.getElementById("dot").className = "dot off";
    document.getElementById("livetxt").textContent = T.offline;
  }
}
refresh();
setInterval(refresh, 2000);
</script>
</body>
</html>
"""


def render_page(lang: str = "en", allow_setup: bool = False, csrf_token: str = "") -> str:
    cat = monitor_strings.catalog(lang)
    s = cat["strings"]
    logo = '<img src="/logo.jpg" alt="threskor">' if logo_path() else ""
    storage_cat = storage_catalog.localized_catalog(cat["language"])
    out = PAGE
    for key, value in (
        ("__LANG__", html.escape(cat["language"])),
        ("__TITLE__", html.escape(s["title"])),
        ("__SUBTITLE__", html.escape(s["subtitle"])),
        ("__PRIVACY__", html.escape(s["privacy"])),
        ("__NAV_APPS__", html.escape(s["applications"])),
        ("__NAV_SETUP__", html.escape(s["storage_setup"])),
        ("__LOGO__", logo),
        ("__VERSION__", html.escape(__version__)),
        ("__STRINGS__", json.dumps(s, ensure_ascii=False)),
        ("__COLORS__", json.dumps(STATE_COLORS)),
        ("__MODE_COLORS__", json.dumps(MODE_COLORS)),
        ("__STATE_LABELS__", json.dumps(cat["states"], ensure_ascii=False)),
        ("__ALLOW_SETUP__", "true" if allow_setup else "false"),
        ("__CSRF__", json.dumps(csrf_token if allow_setup else "")),
        ("__CATALOG__", json.dumps(storage_cat, ensure_ascii=False)),
    ):
        out = out.replace(key, value)
    return out


class MonitorServer(ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(self, address, lang: str = "en", allow_setup: bool = False):
        self.lang = monitor_strings.choose_language(lang)
        self.allow_setup = bool(allow_setup)
        self.csrf_token = secrets.token_urlsafe(32) if self.allow_setup else ""
        super().__init__(address, MonitorHandler)


class MonitorHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def _send(self, code: int, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code: int, payload: dict):
        self._send(code, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _check_same_origin(self) -> bool:
        host = (self.headers.get("Host") or "").split(":", 1)[0].strip("[]").lower()
        if host and host not in LOOPBACK:
            return False
        sfs = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if sfs and sfs not in ("same-origin", "none"):
            return False
        origin = (self.headers.get("Origin") or "").strip()
        if origin:
            parts = urllib.parse.urlparse(origin)
            ohost = (parts.hostname or "").lower()
            if ohost not in LOOPBACK:
                return False
        token = (self.headers.get("X-Threskor-Token") or "").strip()
        expected = getattr(self.server, "csrf_token", "")
        if not expected or not hmac.compare_digest(token, expected):
            return False
        return True

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        lang = monitor_strings.choose_language((query.get("lang") or [self.server.lang])[0])
        try:
            if path in ("/", "/index.html"):
                page = render_page(lang, allow_setup=self.server.allow_setup, csrf_token=self.server.csrf_token)
                self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
            elif path in ("/settings", "/settings/"):
                if not self.server.allow_setup:
                    self._json(404, {"error": "settings are available with monitor --allow-setup"})
                    return
                from . import settings
                saved = ""
                try:
                    from . import config as config_mod
                    saved = str(config_mod.load().get("language") or "")
                except Exception:
                    saved = ""
                chosen = (query.get("lang") or [saved or self.server.lang])[0]
                page = settings.render(monitor_strings.choose_language(chosen), self.server.csrf_token)
                self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
            elif path == "/api/settings":
                if not self.server.allow_setup:
                    self._json(404, {"error": "not found"})
                    return
                host = (self.headers.get("Host") or "").split(":", 1)[0].strip("[]").lower()
                if host and host not in LOOPBACK:
                    self._json(403, {"error": "forbidden host"})
                    return
                from . import settings
                self._json(200, settings.state(lang))
            elif path == "/logo.jpg":
                logo = logo_path()
                if not logo:
                    self._json(404, {"error": "no logo"})
                    return
                with open(logo, "rb") as fh:
                    self._send(200, fh.read(), "image/jpeg")
            elif path == "/api/overview":
                self._json(200, monitor_stats.overview())
            elif path == "/api/app":
                bundle = (query.get("bundle_id") or [""])[0]
                data = monitor_stats.detail(bundle) if bundle else None
                if data is None:
                    self._json(404, {"error": "not found"})
                else:
                    self._json(200, data)
            elif path == "/api/strings":
                self._json(200, monitor_strings.catalog(lang))
            elif path == "/api/storage/catalog":
                self._json(200, storage_catalog.localized_catalog(lang))
            elif path == "/api/storage/status":
                bundle = (query.get("bundle_id") or [""])[0]
                if bundle:
                    self._json(200, storage_sync.safe_app_storage(bundle))
                else:
                    self._json(200, {"applications": storage_sync.all_apps_storage()})
            else:
                self._json(404, {"error": "not found"})
        except Exception as exc:
            try:
                self._json(500, {"error": "monitor error: %s" % exc.__class__.__name__})
            except Exception:
                pass

    do_HEAD = do_GET

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        settings_action = path[len("/api/settings/"):] if path.startswith("/api/settings/") else ""
        if not self.server.allow_setup or (path not in ("/api/storage/save", "/api/storage/autofill") and not settings_action):
            self._json(405, {"error": "read only"})
            return
        if not self._check_same_origin():
            self._json(403, {"error": "forbidden cross site or missing token"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self._json(400, {"error": "invalid content length"})
            return
        if length < 0 or (length == 0 and not settings_action) or length > 262144:
            self._json(400, {"error": "invalid body size"})
            return
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
        except Exception:
            self._json(400, {"error": "invalid json"})
            return
        if not isinstance(body, dict):
            self._json(400, {"error": "json object required"})
            return
        try:
            if settings_action:
                from . import settings
                out = settings.handle(settings_action, body)
                self._json(200, dict(out, ok=True))
            elif path == "/api/storage/save":
                st = storage_sync.configure_app_storage(
                    body.get("bundle_id", ""),
                    body.get("mode", "mac"),
                    provider=body.get("provider", ""),
                    fields=body.get("fields") if isinstance(body.get("fields"), dict) else {},
                    secrets=body.get("secrets") if isinstance(body.get("secrets"), dict) else {},
                )
                self._json(200, {"ok": True, "storage": st})
            elif path == "/api/storage/autofill":
                res = storage_sync.autofill_app_storage(body.get("bundle_id", ""), apply=True)
                self._json(200, res)
        except Exception as exc:
            self._json(400, {"error": str(exc)})

    def _refuse(self):
        self._json(405, {"error": "read only"})

    do_PUT = do_DELETE = do_PATCH = _refuse


def make_server(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT, lang: str = "en", allow_setup: bool = False) -> MonitorServer:
    if host not in LOOPBACK:
        raise ValueError("The monitor listens only on this computer (127.0.0.1, ::1 or localhost).")
    return MonitorServer((host, int(port)), lang, allow_setup=allow_setup)


def serve(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT, lang: str = "en", say=print, allow_setup: bool = False) -> int:
    server = make_server(host, port, lang, allow_setup=allow_setup)
    shown = "[%s]" % host if ":" in host else host
    say("Threskor monitor: http://%s:%d/" % (shown, server.server_address[1]))
    say("It listens only on this computer. Press Control C to stop it.")
    if allow_setup:
        say("Local setup panel enabled on loopback with session CSRF protection.")
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
