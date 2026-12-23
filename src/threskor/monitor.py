"""Local visual monitor for the human who supervises Threskor.

A small web server from the Python standard library, bound to the loopback address only.
It shows every application in real time with its status and usage statistics, and clicking an
application opens its detailed analytics, and all data comes from local files. It serves only GET
calls, never writes anything, makes no external request and collects no personal data.

Modules, each isolated:
  monitor_stats    computes the local statistics
  monitor_strings  holds the texts for translation
  monitor_page     builds the page
  monitor          serves the page and the JSON data
"""

import html
import json
import os
import socket
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__, monitor_stats, monitor_strings

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
LOOPBACK = ("127.0.0.1", "::1", "localhost")

STATE_COLORS = {
    "verified": "#8aa0b8", "uploaded": "#5aa9e6", "processing": "#f2c14e", "processed": "#7cc6fe",
    "canary": "#f29e4c", "canary_passed": "#6fcf97", "canary_failed": "#eb5757", "fleet": "#27ae60",
    "rolled_back": "#bb6bd9", "expired": "#9b9b9b", "failed": "#c0392b",
}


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
:root{--bg:#0d1117;--card:#161b22;--line:#2a313c;--txt:#e6edf3;--muted:#8b949e;--accent:#58a6ff}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--txt);font:15px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Helvetica,Arial,sans-serif}
header{display:flex;align-items:center;gap:16px;padding:18px 28px;border-bottom:1px solid var(--line);background:#0b0f14}
header img{height:52px;border-radius:10px}
header h1{margin:0;font-size:22px}
header p{margin:2px 0 0;color:var(--muted);font-size:13px}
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
.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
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
svg text{fill:#8b949e;font-size:11px}
</style>
</head>
<body>
<header>
__LOGO__
<div><h1>__TITLE__</h1><p>__SUBTITLE__</p><p>__PRIVACY__</p></div>
<div class="live"><span id="dot" class="dot"></span><span id="livetxt"></span><span id="updated"></span><span>v__VERSION__</span></div>
</header>
<main id="main"></main>
<script>
const T = __STRINGS__;
const COLORS = __COLORS__;
const STATES = __STATE_LABELS__;
let current = null;
let timer = null;
const esc = s => String(s === undefined || s === null ? "" : s).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const st = s => STATES[s] || String(s || "").replace(/_/g, " ");
const pill = s => s ? '<span class="pill" style="background:' + (COLORS[s] || "#8aa0b8") + '">' + esc(st(s)) + '</span>' : '<span class="muted">' + esc(T.none) + '</span>';
const when = s => s ? esc(s.replace("T", " ").replace("Z", " UTC")) : esc(T.never);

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
  const max = Math.max(...entries.map(e => e[1]));
  const rh = 34, w = 560;
  let s = '<svg viewBox="0 0 ' + w + ' ' + (entries.length * rh + 4) + '" width="100%">';
  entries.forEach(([k, v], i) => {
    const y = i * rh + 2, bw = Math.max(2, (w - 40) * v / max);
    s += '<text x="0" y="' + (y + 11) + '"><tspan style="fill:#e6edf3">' + esc(st(k)) + '</tspan>  ' + v + '</text>';
    s += '<rect x="0" y="' + (y + 16) + '" width="' + bw + '" height="12" rx="3" fill="' + (COLORS[k] || "#58a6ff") + '"/>';
  });
  return s + '</svg>';
}

function donut(parts){
  const total = parts.reduce((a, p) => a + p[1], 0);
  const r = 52, c = 2 * Math.PI * r;
  let s = '<svg viewBox="0 0 140 140" width="140" height="140"><circle cx="70" cy="70" r="' + r + '" fill="none" stroke="#0d1117" stroke-width="16"/>';
  let off = 0;
  if (total) parts.forEach(p => {
    const len = c * p[1] / total;
    s += '<circle cx="70" cy="70" r="' + r + '" fill="none" stroke="' + p[2] + '" stroke-width="16" stroke-dasharray="' + len + ' ' + (c - len) + '" stroke-dashoffset="' + (-off) + '" transform="rotate(-90 70 70)"><title>' + esc(p[0]) + ': ' + p[1] + '</title></circle>';
    off += len;
  });
  s += '<text x="70" y="76" text-anchor="middle" style="fill:#e6edf3;font-size:22px">' + total + '</text></svg>';
  let legend = '<div class="legend" style="flex-direction:column">';
  parts.forEach(p => legend += '<span><i style="background:' + p[2] + '"></i>' + esc(p[0]) + ' ' + p[1] + '</span>');
  return '<div class="row">' + s + legend + '</div></div>';
}

function renderOverview(d){
  const t = d.totals;
  let h = '<div class="kpis">' + kpi(t.applications, T.applications) + kpi(t.builds, T.builds) + kpi(t.releases, T.releases) + kpi(t.rollbacks, T.rollbacks) + kpi(t.failures, T.failures) + kpi(d.inbox_workers, T.workers) + '</div>';
  h += '<h2>' + esc(T.overview) + '</h2><div class="hint">' + esc(T.click_hint) + '</div>';
  if (!d.applications.length) h += '<p class="muted">' + esc(T.no_apps) + '</p>';
  h += '<div class="grid">';
  d.applications.forEach(a => {
    h += '<div class="card" data-app="' + esc(a.bundle_id) + '" tabindex="0" role="button">';
    h += '<div class="row" style="justify-content:space-between"><h3>' + esc(a.name || a.bundle_id) + '</h3>' + pill(a.current_state) + '</div>';
    h += '<div class="sub">' + esc(a.name ? a.bundle_id : "") + (a.configured ? ' · ' + esc(T.configured) : '') + '</div>';
    if (a.error) { h += '<p class="muted">' + esc(a.error) + '</p></div>'; return; }
    h += '<div class="muted" style="font-size:12px">' + esc(T.current) + ': ' + esc(a.current_version || "") + ' (' + esc(a.current_build || "") + ') · ' + esc(T.last_activity) + ': ' + when(a.last_activity) + '</div>';
    h += stateBar(a.states);
    h += '<div class="stats"><div><b>' + a.builds + '</b><span>' + esc(T.builds) + '</span></div><div><b>' + a.deliveries + '</b><span>' + esc(T.deliveries) + '</span></div><div><b>' + a.releases + '</b><span>' + esc(T.releases) + '</span></div><div><b>' + a.failures + '</b><span>' + esc(T.failures) + '</span></div></div>';
    h += '</div>';
  });
  h += '</div>';
  document.getElementById("main").innerHTML = h;
  document.querySelectorAll(".card").forEach(c => {
    const open = () => { location.hash = "#app=" + encodeURIComponent(c.dataset.app); };
    c.addEventListener("click", open);
    c.addEventListener("keydown", e => { if (e.key === "Enter") open(); });
  });
}

function table(head, rows){
  if (!rows.length) return '<p class="muted">' + esc(T.none) + '</p>';
  let s = '<table><tr>' + head.map(x => '<th>' + esc(x) + '</th>').join('') + '</tr>';
  rows.forEach(r => s += '<tr>' + r.map(x => '<td>' + x + '</td>').join('') + '</tr>');
  return s + '</table>';
}

function renderDetail(d){
  const a = d.summary, s = d.settings;
  let h = '<button class="back" id="back">&#8592; ' + esc(T.back) + '</button>';
  h += '<div class="row" style="justify-content:space-between"><h2>' + esc(T.detail) + ': ' + esc(a.name || a.bundle_id) + '</h2>' + pill(a.current_state) + '</div>';
  h += '<div class="kpis">' + kpi(a.builds, T.builds) + kpi(a.deliveries, T.deliveries) + kpi(a.canary_passed, T.canary_passed) + kpi(a.canary_failed, T.canary_failed) + kpi(a.releases, T.releases) + kpi(a.rollbacks, T.rollbacks) + kpi(a.failures, T.failures) + kpi(a.successes, T.successes) + '</div>';
  h += '<div class="two">';
  h += '<div class="panel"><h2>' + esc(T.states) + '</h2>' + donut(Object.entries(a.states).filter(e => e[1]).map(e => [st(e[0]), e[1], COLORS[e[0]] || "#8aa0b8"])) + stateBar(a.states) + '</div>';
  h += '<div class="panel"><h2>' + esc(T.activity_time) + '</h2>' + barsSvg(d.activity_over_time, "day", "events", "#58a6ff") + '</div>';
  h += '<div class="panel"><h2>' + esc(T.transitions) + '</h2>' + hbarsSvg(d.transitions) + '</div>';
  h += '<div class="panel" style="grid-column:1/-1"><h2>' + esc(T.settings) + '</h2><div class="stats" style="grid-template-columns:repeat(auto-fit,minmax(150px,1fr))">' + [[T.bundle_id, a.bundle_id], [T.app_id, s.app_id || T.none], [T.canary_group, s.canary_group], [T.fleet_group, s.fleet_group], [T.platform, s.platform], [T.mode, (a.modes || []).map(m => T[m] || m).join(', ') || T.none]].map(e => '<div style="padding:8px;min-width:0"><span style="display:block">' + esc(e[0]) + '</span><b style="display:block;font-size:14px;overflow-wrap:anywhere">' + esc(e[1]) + '</b></div>').join('') + '</div>' +
      '<h2>' + esc(T.bots) + '</h2>' + (Object.keys(a.providers).length ? '<div class="row">' + Object.entries(a.providers).map(e => '<span class="step">' + esc(e[0]) + (e[1] ? ' · ' + e[1] : '') + '</span>').join('') + '</div>' : '<p class="muted">' + esc(T.none) + '</p>') + '</div>';
  h += '</div>';
  h += '<div class="panel"><h2>' + esc(T.versions) + '</h2>' + table([T.build, T.version, T.state, T.checksum, T.mode, T.bots, T.source],
      d.builds.map(b => [esc(b.build), esc(b.version), pill(b.state), '<code>' + esc(b.ipa_sha256) + '</code>', esc(b.mock ? T.mock : T.real), esc(b.provider || T.none), esc(b.source || T.none)])) + '</div>';
  h += '<div class="panel"><h2>' + esc(T.history) + '</h2>';
  if (!d.builds.length) h += '<p class="muted">' + esc(T.none) + '</p>';
  d.builds.forEach(b => {
    h += '<div class="build"><div class="row">' + pill(b.state) + '<b>' + esc(T.version) + ' ' + esc(b.version) + '</b><span>' + esc(T.build) + ' ' + esc(b.build) + '</span></div><div class="steps">';
    b.history.forEach(x => h += '<span class="step"><i style="display:inline-block;width:8px;height:8px;border-radius:50%;background:' + (COLORS[x.state] || "#8aa0b8") + ';margin-right:5px"></i>' + esc(st(x.state)) + ' <span class="muted">' + when(x.at) + '</span>' + (x.note ? ' · ' + esc(x.note) : '') + '</span>');
    h += '</div></div>';
  });
  h += '</div>';
  h += '<div class="two"><div class="panel"><h2>' + esc(T.timeline) + '</h2>' + table([T.time, T.build, T.state, T.note], d.timeline.slice().reverse().map(e => [when(e.at), esc(e.build), pill(e.state), esc(e.note)])) + '</div>';
  h += '<div class="panel"><h2>' + esc(T.inbox) + '</h2>' + table([T.time, T.package, T.bots, T.result, T.note], d.inbox_activity.slice().reverse().map(e => [when(e.at), esc(e.package), esc(e.provider || T.none), esc(e.result), esc(e.reason)])) + '</div></div>';
  document.getElementById("main").innerHTML = h;
  document.getElementById("back").addEventListener("click", () => { location.hash = ""; });
}

function route(){
  const m = location.hash.match(/app=([^&]+)/);
  current = m ? decodeURIComponent(m[1]) : null;
  refresh();
}

async function refresh(){
  try {
    const url = current ? "/api/app?bundle_id=" + encodeURIComponent(current) : "/api/overview";
    const r = await fetch(url, {cache: "no-store"});
    if (r.status === 404) { document.getElementById("main").innerHTML = '<button class="back" onclick="location.hash=\'\'">&#8592; ' + esc(T.back) + '</button><p>' + esc(T.not_found) + '</p>'; return; }
    const d = await r.json();
    if (current) renderDetail(d); else renderOverview(d);
    document.getElementById("dot").className = "dot";
    document.getElementById("livetxt").textContent = T.live;
    document.getElementById("updated").textContent = "· " + T.updated + " " + d.generated_at.replace("T", " ").replace("Z", " UTC");
  } catch (e) {
    document.getElementById("dot").className = "dot off";
    document.getElementById("livetxt").textContent = T.offline;
  }
}
window.addEventListener("hashchange", route);
route();
timer = setInterval(refresh, 2000);
</script>
</body>
</html>
""";


def render_page(lang: str) -> bytes:
    strings = monitor_strings.catalog(lang)
    labels = {s: monitor_strings.state_label(lang, s) for s in STATE_COLORS}
    logo = logo_path()
    logo_html = '<img src="/logo.jpg" alt="threskor">' if logo else ""
    page = PAGE
    for key, value in (
        ("__LANG__", html.escape(lang)),
        ("__TITLE__", html.escape(strings["title"])),
        ("__SUBTITLE__", html.escape(strings["subtitle"])),
        ("__PRIVACY__", html.escape(strings["privacy"])),
        ("__LOGO__", logo_html),
        ("__VERSION__", html.escape(__version__)),
        ("__STRINGS__", json.dumps(strings, ensure_ascii=False).replace("</", "<\\/")),
        ("__COLORS__", json.dumps(STATE_COLORS)),
        ("__STATE_LABELS__", json.dumps(labels, ensure_ascii=False).replace("</", "<\\/")),
    ):
        page = page.replace(key, value)
    return page.encode("utf-8")


class MonitorServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, lang):
        self.lang = lang
        if ":" in address[0]:
            self.address_family = socket.AF_INET6
        super().__init__(address, MonitorHandler)


class MonitorHandler(BaseHTTPRequestHandler):
    server_version = "ThreskorMonitor"
    sys_version = ""

    def log_message(self, fmt, *args):
        pass

    def _send(self, status, body: bytes, ctype: str):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; "
                         "script-src 'unsafe-inline'; connect-src 'self'")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status, data):
        self._send(status, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").strip()
        if host.startswith("["):
            name = host[1:host.find("]")] if "]" in host else host
        else:
            name = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
        return name in LOOPBACK or name == ""

    def do_GET(self):
        try:
            if not self._host_ok():
                self._json(403, {"error": "forbidden host"})
                return
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            lang = self.server.lang
            query = urllib.parse.parse_qs(parsed.query)
            if "lang" in query:
                lang = monitor_strings.choose_language(query["lang"][0])
            if path in ("/", "/index.html"):
                self._send(200, render_page(lang), "text/html; charset=utf-8")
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
            else:
                self._json(404, {"error": "not found"})
        except Exception as exc:
            try:
                self._json(500, {"error": "monitor error: %s" % exc.__class__.__name__})
            except Exception:
                pass

    do_HEAD = do_GET

    def _refuse(self):
        self._json(405, {"error": "read only"})

    do_POST = do_PUT = do_DELETE = do_PATCH = _refuse


def make_server(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT, lang: str = "en") -> MonitorServer:
    if host not in LOOPBACK:
        raise ValueError("The monitor listens only on this computer (127.0.0.1, ::1 or localhost).")
    return MonitorServer((host, int(port)), lang)


def serve(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT, lang: str = "en", say=print) -> int:
    server = make_server(host, port, lang)
    shown = "[%s]" % host if ":" in host else host
    say("Threskor monitor: http://%s:%d/" % (shown, server.server_address[1]))
    say("It listens only on this computer. Press Control C to stop it.")
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
