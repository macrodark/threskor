"""Visual settings of Threskor for the owner.

The page is served by the local monitor at /settings and is available only when the monitor
runs with the setup panel enabled (monitor --allow-setup). Every write uses the same protection
as the existing setup panel: loopback Host, same origin and the session CSRF token.

Secrets are never sent back to the browser. The page only learns whether each secret is present.
A new bot token is returned once, in the response to the generate action, and never stored.
"""

import io
import json
import os

from . import (apps as apps_mod, assignments, bot_tokens, config as config_mod, license_gate,
               project_api, project_docs, storage_catalog, storage_sync)
from .errors import ConfigError, ThreskorError

TEXT_FIELDS = ("key_path", "key_id", "app_id", "canary_group", "fleet_group", "commercial_license_path")


def _present(value) -> bool:
    return bool(str(value or "").strip())


def state(lang: str = "en") -> dict:
    cfg = config_mod.load()
    key_path = os.path.expanduser(str(cfg.get("key_path") or ""))
    apps = []
    for a in config_mod.apps(cfg):
        item = dict(a)
        try:
            item["storage_safe"] = storage_sync.safe_app_storage(a["bundle_id"], cfg)
        except Exception as exc:
            item["storage_safe"] = {"error": exc.__class__.__name__}
        item["xcode"] = a.get("xcode") or {k: "" for k in config_mod.XCODE_FIELDS}
        apps.append(item)
    held = os.path.join(config_mod.home_dir(), "held")
    waiting = sorted(n for n in os.listdir(held) if os.path.isdir(os.path.join(held, n))) if os.path.isdir(held) else []
    try:
        ports = project_api.status()
    except Exception:
        ports = []
    return {
        "app_store_connect": {
            "key_path": cfg.get("key_path", ""),
            "key_id": cfg.get("key_id", ""),
            "key_file_present": bool(key_path) and os.path.isfile(key_path),
            "issuer_id_present": _present(cfg.get("issuer_id")),
            "app_id": cfg.get("app_id", ""),
        },
        "apps": apps,
        "general": {k: cfg.get(k) for k in ("platform", "canary_group", "fleet_group", "inbox_workers",
                                            "processing_timeout_minutes", "poll_seconds", "api_port")},
        "license": {"offering_mode": cfg.get("offering_mode"), "commercial_license_path": cfg.get("commercial_license_path", ""),
                    "modes": list(license_gate.MODES)},
        "language": cfg.get("language", "en"),
        "real_upload": {"authorized": cfg.get("real_upload_authorized") is not False,
                        "by": cfg.get("real_upload_authorized_by", ""), "at": cfg.get("real_upload_authorized_at", "")},
        "catalog": storage_catalog.localized_catalog(lang),
        "platforms": list(config_mod.PLATFORMS),
        "xcode_fields": list(config_mod.XCODE_FIELDS),
        "assignments": assignments.list_assignments(),
        "project_apis": ports,
        "tokens": bot_tokens.list_tokens(),
        "permissions": list(bot_tokens.PERMISSIONS),
        "rejections": assignments.rejections(20),
        "held_packages": waiting,
        "schema": cfg.get("schema"),
    }


def _save_general(body: dict) -> dict:
    asc = body.get("app_store_connect") if isinstance(body.get("app_store_connect"), dict) else {}
    general = body.get("general") if isinstance(body.get("general"), dict) else {}
    lic = body.get("license") if isinstance(body.get("license"), dict) else {}
    changes = {}
    for k in TEXT_FIELDS:
        src = asc if k in ("key_path", "key_id", "app_id") else (lic if k == "commercial_license_path" else general)
        if k in src and src[k] is not None:
            v = str(src[k]).strip()
            changes[k] = os.path.abspath(os.path.expanduser(v)) if k in ("key_path", "commercial_license_path") and v else v
    if asc.get("issuer_id"):
        changes["issuer_id"] = str(asc["issuer_id"]).strip()
    if asc.get("clear_issuer_id") is True:
        changes["issuer_id"] = ""
    if general.get("platform"):
        changes["platform"] = config_mod.validate_platform(str(general["platform"]))
    if general.get("inbox_workers") not in (None, ""):
        changes["inbox_workers"] = config_mod.validate_workers(general["inbox_workers"])
    for k in ("processing_timeout_minutes", "poll_seconds"):
        if general.get(k) not in (None, ""):
            try:
                n = int(general[k])
            except (TypeError, ValueError):
                raise ConfigError("%s must be a whole number." % k)
            if n < 1:
                raise ConfigError("%s must be at least 1." % k)
            changes[k] = n
    if general.get("api_port") not in (None, ""):
        try:
            port = int(general["api_port"])
        except (TypeError, ValueError):
            raise ConfigError("The API port must be a whole number.")
        if not 1024 <= port <= 65535 or port == 8765:
            raise ConfigError("The API port must be between 1024 and 65535 and not 8765.")
        changes["api_port"] = port
    if lic.get("offering_mode"):
        if lic["offering_mode"] not in license_gate.MODES:
            raise ConfigError("Unknown license mode.")
        changes["offering_mode"] = lic["offering_mode"]
    if "language" in body:
        lang = str(body.get("language") or "en").lower()
        if lang not in ("en", "es"):
            raise ConfigError("Language must be en or es.")
        changes["language"] = lang

    def change(cfg):
        cfg.update(changes)

    config_mod.update(change)
    return {"saved": sorted(changes)}


def _save_app(body: dict) -> dict:
    bundle = str(body.get("bundle_id") or "").strip()
    if not bundle:
        raise ConfigError("Name the application with its bundle id.")
    fields = {k: str(body.get(k) or "").strip() for k in ("app_id", "name", "canary_group", "fleet_group")}
    platform = str(body.get("platform") or "").strip()
    fields["platform"] = config_mod.validate_platform(platform) if platform else ""
    xcode = body.get("xcode") if isinstance(body.get("xcode"), dict) else None

    def change(cfg):
        kept = [a for a in config_mod.apps(cfg) if a["bundle_id"] != bundle]
        entry = dict(config_mod.find_app(cfg, bundle) or {"bundle_id": bundle})
        for k, v in fields.items():
            entry[k] = v
        if xcode is not None:
            entry["xcode"] = {k: str(xcode.get(k) or "").strip() for k in config_mod.XCODE_FIELDS}
        kept.append(entry)
        cfg["apps"] = sorted(kept, key=lambda a: a["bundle_id"])

    config_mod.update(change)
    return {"bundle_id": bundle}


def _remove_app(body: dict) -> dict:
    bundle = str(body.get("bundle_id") or "").strip()
    removed = []

    def change(cfg):
        before = config_mod.apps(cfg)
        cfg["apps"] = [a for a in before if a["bundle_id"] != bundle]
        removed.append(len(before) - len(cfg["apps"]))

    config_mod.update(change)
    if not removed or not removed[0]:
        raise ConfigError("The application %s is not in the list." % bundle)
    return {"bundle_id": bundle, "removed": True}


def _save_storage(body: dict) -> dict:
    bundle = str(body.get("bundle_id") or "").strip()
    return storage_sync.configure_app_storage(
        bundle, str(body.get("mode") or "mac"), provider=str(body.get("provider") or ""),
        fields=body.get("fields") if isinstance(body.get("fields"), dict) else {},
        secrets=body.get("secrets") if isinstance(body.get("secrets"), dict) else {})


def _real_upload(body: dict) -> dict:
    value = body.get("authorized")
    if not isinstance(value, bool):
        raise ConfigError("authorized must be true or false.")
    from . import registry

    def change(cfg):
        cfg["real_upload_authorized"] = value
        cfg["real_upload_authorized_by"] = "owner"
        cfg["real_upload_authorized_at"] = registry.now()

    config_mod.update(change)
    return {"authorized": value}


def _diagnostics() -> dict:
    from . import cli
    import argparse
    buf = io.StringIO()
    import contextlib
    with contextlib.redirect_stdout(buf):
        code = cli.cmd_doctor(argparse.Namespace(mock=True, check_apple=False))
    return {"exit_code": code, "report": buf.getvalue()}


def _held(body: dict, approve: bool) -> dict:
    from . import cli
    import argparse
    names = body.get("names") if isinstance(body.get("names"), list) else []
    ns = argparse.Namespace(mock=True, workers=None, sync=False, held=not approve,
                            approve=[str(n) for n in names] if approve else None)
    buf = io.StringIO()
    import contextlib
    with contextlib.redirect_stdout(buf):
        code = cli._inbox_dispatch(ns)
    return {"exit_code": code, "output": buf.getvalue()}


def handle(action: str, body: dict) -> dict:
    """Run one settings action of the owner. Raises on error of that action only."""
    try:
        from . import migrations
        migrations.migrate_config()
    except Exception:
        pass
    if action == "save":
        return _save_general(body)
    if action == "app-save":
        return _save_app(body)
    if action == "app-remove":
        return _remove_app(body)
    if action == "storage-save":
        return {"storage": _save_storage(body)}
    if action == "real-upload":
        return _real_upload(body)
    if action == "diagnostics":
        return _diagnostics()
    if action == "token-create":
        try:
            return {"token": bot_tokens.create(body.get("bot", ""), body.get("apps") or [],
                                               body.get("permissions") or [], str(body.get("expires") or ""))}
        except bot_tokens.TokenError as exc:
            raise ConfigError(str(exc))
    if action == "token-revoke":
        try:
            return {"revoked": bot_tokens.revoke(str(body.get("id") or ""))}
        except bot_tokens.TokenError as exc:
            raise ConfigError(str(exc))
    if action == "assign":
        out = assignments.owner_assign(str(body.get("bundle_id") or ""), str(body.get("bot") or ""))
        return {"assignment": out}
    if action == "release":
        return {"released": assignments.release(str(body.get("bundle_id") or ""))}
    if action == "functionality-save":
        return {"functionality": project_docs.write(str(body.get("bundle_id") or ""), body.get("functionality") or {})}
    if action == "functionality-read":
        return {"functionality": project_docs.read(str(body.get("bundle_id") or ""))}
    if action == "held-approve":
        return _held(body, True)
    raise ConfigError("Unknown settings action.")


PAGE = r"""<!doctype html>
<html lang="__LANG__"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Threskor settings</title>
<style>
body{margin:0;background:#0d1117;color:#e6edf3;font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Helvetica,Arial,sans-serif}
header{padding:16px 26px;border-bottom:1px solid #2a313c;display:flex;gap:16px;align-items:center}
header a{color:#58a6ff}
main{padding:18px 26px;max-width:1200px;margin:auto}
section{background:#161b22;border:1px solid #2a313c;border-radius:12px;padding:14px 18px;margin-bottom:16px}
h2{font-size:16px;margin:0 0 10px}
label{display:block;color:#8b949e;font-size:12px;margin-top:6px}
input,select,textarea{background:#0d1117;color:#e6edf3;border:1px solid #2a313c;border-radius:6px;padding:6px 8px;width:100%;box-sizing:border-box}
.row{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:10px}
button{background:#238636;color:#fff;border:0;border-radius:6px;padding:7px 14px;cursor:pointer;margin-top:10px}
button.sec{background:#21262d;border:1px solid #2a313c}
button.danger{background:#8b2c2c}
table{width:100%;border-collapse:collapse;font-size:13px}td,th{border-bottom:1px solid #2a313c;padding:5px;text-align:left}
.msg{margin:8px 0;color:#3fb950}.msg.err{color:#f85149}
.once{background:#3b2f0b;border:1px solid #d29922;padding:10px;border-radius:8px;word-break:break-all;margin-top:8px}
.muted{color:#8b949e}
.app{border:1px solid #2a313c;border-radius:8px;padding:10px;margin-top:10px}
</style></head><body>
<header><h1 style="margin:0">Threskor settings</h1><a href="/">Monitor</a><span class="muted" id="langLabel"></span></header>
<main><div id="msg" class="msg"></div><div id="root"></div></main>
<script>
const CSRF = __CSRF__;
const L = {
 en:{asc:"App Store Connect",apps:"Applications",general:"General",license:"License",lang:"Interface language",loc:"Location and providers",
     xcode:"Xcode build per application",diag:"Diagnostics",assign:"Assignments (owner)",tokens:"Bot API tokens",upload:"Real TestFlight upload",
     held:"Inbox packages waiting for the owner",save:"Save",present:"present",missing:"missing",keep:"leave empty to keep",generate:"Generate",
     revoke:"Revoke",assignb:"Assign",release:"Release",run:"Run diagnostics",approve:"Approve",remove:"Remove",add:"Save application",once:"Copy this token now. It is shown only once.",
     on:"authorized",off:"switched off",func:"Functionality field (JSON)"},
 es:{asc:"App Store Connect",apps:"Aplicaciones",general:"General",license:"Licencia",lang:"Idioma de la interfaz",loc:"Ubicacion y proveedores",
     xcode:"Construccion con Xcode por aplicacion",diag:"Diagnostico",assign:"Asignaciones (dueno)",tokens:"Tokens de API para bots",upload:"Subida real a TestFlight",
     held:"Paquetes de bandeja en espera del dueno",save:"Guardar",present:"presente",missing:"falta",keep:"dejar vacio para conservar",generate:"Generar",
     revoke:"Revocar",assignb:"Asignar",release:"Liberar",run:"Ejecutar diagnostico",approve:"Aprobar",remove:"Quitar",add:"Guardar aplicacion",once:"Copia este token ahora. Se muestra una sola vez.",
     on:"autorizada",off:"apagada",func:"Campo de funcionalidad (JSON)"}
};
let S = null, T = L.en;
const esc = s => String(s === undefined || s === null ? "" : s).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
function msg(t, err){ const m = document.getElementById("msg"); m.textContent = t; m.className = "msg" + (err ? " err" : ""); }
async function api(path, body){
  const r = await fetch(path, {method: body ? "POST" : "GET", headers: {"Content-Type": "application/json", "X-Threskor-Token": CSRF}, body: body ? JSON.stringify(body) : undefined});
  const j = await r.json();
  if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
  return j;
}
async function act(action, body){
  try { const j = await api("/api/settings/" + action, body || {}); msg("OK"); await load(); return j; }
  catch (e) { msg(String(e.message || e), true); return null; }
}
const v = id => (document.getElementById(id) || {}).value || "";
function inp(id, label, value, type){ return '<label>' + esc(label) + '</label><input id="' + id + '" type="' + (type || "text") + '" value="' + esc(value) + '">'; }
function sel(id, label, options, value){ return '<label>' + esc(label) + '</label><select id="' + id + '">' + options.map(o => '<option value="' + esc(o) + '"' + (o === value ? ' selected' : '') + '>' + esc(o) + '</option>').join("") + '</select>'; }
function render(){
  T = L[S.language] || L.en;
  document.getElementById("langLabel").textContent = S.language;
  const a = S.app_store_connect, g = S.general;
  let h = '';
  h += '<section><h2>' + T.asc + '</h2><div class="row"><div>' + inp("key_path", "Key file (.p8) " + (a.key_file_present ? T.present : T.missing), a.key_path) + '</div><div>' +
    inp("key_id", "Key ID", a.key_id) + '</div><div>' + inp("issuer_id", "Issuer ID (" + (a.issuer_id_present ? T.present : T.missing) + ", " + T.keep + ")", "", "password") +
    '</div><div>' + inp("app_id", "App ID", a.app_id) + '</div></div><button onclick="saveGeneral()">' + T.save + '</button></section>';
  h += '<section><h2>' + T.general + '</h2><div class="row"><div>' + sel("platform", "Platform", S.platforms, g.platform) + '</div><div>' + inp("canary_group", "Canary group", g.canary_group) +
    '</div><div>' + inp("fleet_group", "Fleet group", g.fleet_group) + '</div><div>' + inp("inbox_workers", "Inbox workers", g.inbox_workers, "number") + '</div><div>' +
    inp("processing_timeout_minutes", "Processing timeout (minutes)", g.processing_timeout_minutes, "number") + '</div><div>' + inp("poll_seconds", "Poll interval (seconds)", g.poll_seconds, "number") +
    '</div><div>' + inp("api_port", "General bot API port", g.api_port, "number") + '</div></div><h2 style="margin-top:14px">' + T.license + '</h2><div class="row"><div>' +
    sel("offering_mode", "Offering mode", S.license.modes, S.license.offering_mode) + '</div><div>' + inp("commercial_license_path", "Commercial license path", S.license.commercial_license_path) +
    '</div><div>' + sel("language", T.lang, ["en", "es"], S.language) + '</div></div><button onclick="saveGeneral()">' + T.save + '</button></section>';
  h += '<section><h2>' + T.upload + '</h2><p>' + (S.real_upload.authorized ? T.on : T.off) + ' <span class="muted">' + esc(S.real_upload.by) + ' ' + esc(S.real_upload.at) +
    '</span></p><button onclick="act(\'real-upload\', {authorized: ' + (S.real_upload.authorized ? 'false' : 'true') + '})">' + (S.real_upload.authorized ? T.off : T.on) + '</button>' +
    '<p class="muted">Threskor never submits an app for App Store review.</p></section>';
  h += '<section><h2>' + T.apps + '</h2><div class="row"><div>' + inp("n_bundle", "Bundle ID", "") + '</div><div>' + inp("n_name", "Name", "") + '</div><div>' + inp("n_appid", "App ID", "") +
    '</div><div>' + sel("n_platform", "Platform", [""].concat(S.platforms), "") + '</div><div>' + inp("n_canary", "Canary group", "") + '</div><div>' + inp("n_fleet", "Fleet group", "") +
    '</div></div><button onclick="act(\'app-save\', {bundle_id: v(\'n_bundle\'), name: v(\'n_name\'), app_id: v(\'n_appid\'), platform: v(\'n_platform\'), canary_group: v(\'n_canary\'), fleet_group: v(\'n_fleet\')})">' + T.add + '</button>';
  const provs = (S.catalog.providers || []);
  S.apps.forEach((app, i) => {
    const st = app.storage_safe || {};
    h += '<div class="app"><b>' + esc(app.bundle_id) + '</b> <span class="muted">' + esc(app.name) + ' app id ' + esc(app.app_id) + '</span> <button class="danger" onclick="act(\'app-remove\', {bundle_id: ' + JSON.stringify(app.bundle_id).replace(/"/g, '&quot;') + '})">' + T.remove + '</button>';
    h += '<div class="row"><div>' + sel("m_" + i, T.loc, ["mac", "server", "dual"], st.mode || "mac") + '</div><div>' + sel("p_" + i, "Provider", [""].concat(provs.map(p => p.id)), st.provider || "") + '</div></div><div class="row" id="pf_' + i + '">';
    const spec = provs.find(p => p.id === st.provider);
    if (spec) spec.fields.forEach(f => {
      const val = f.secret ? "" : ((st.fields || {})[f.key] || "");
      const pres = f.secret ? " (" + ((st.secrets_present || {})[f.key] ? T.present : T.missing) + ")" : "";
      h += '<div>' + inp((f.secret ? "s_" : "f_") + i + "_" + f.key, f.key + pres, val, f.secret ? "password" : "text") + '</div>';
    });
    h += '</div><button class="sec" onclick="saveStorage(' + i + ')">' + T.save + '</button>';
    h += '<h2 style="margin-top:10px">' + T.xcode + '</h2><div class="row">';
    S.xcode_fields.forEach(k => { h += '<div>' + inp("x_" + i + "_" + k, k, (app.xcode || {})[k] || "") + '</div>'; });
    h += '</div><button class="sec" onclick="saveXcode(' + i + ')">' + T.save + '</button>';
    h += '<h2 style="margin-top:10px">' + T.func + '</h2><textarea id="fn_' + i + '" rows="4"></textarea><button class="sec" onclick="loadFunc(' + i + ')">Load</button> <button class="sec" onclick="saveFunc(' + i + ')">' + T.save + '</button></div>';
  });
  h += '</section>';
  h += '<section><h2>' + T.assign + '</h2><table><tr><th>Application</th><th>Bot</th><th>State</th><th>Sub API</th><th></th></tr>';
  S.assignments.forEach(r => { const p = (S.project_apis || []).find(x => x.bundle_id === r.bundle_id) || {};
    h += '<tr><td>' + esc(r.bundle_id) + '</td><td>' + esc(r.bot) + '</td><td>' + esc(r.state) + '</td><td>' + esc(p.port || "") + (p.running ? " running" : "") + '</td><td>' +
      (r.state === "held" ? '<button class="sec" onclick="act(\'release\', {bundle_id: ' + JSON.stringify(r.bundle_id).replace(/"/g, '&quot;') + '})">' + T.release + '</button>' : '') + '</td></tr>'; });
  h += '</table><div class="row"><div>' + inp("as_bundle", "Bundle ID", "") + '</div><div>' + inp("as_bot", "Bot", "") + '</div></div><button onclick="assignBot()">' + T.assignb + '</button><div id="assignOnce"></div>';
  if (S.rejections.length) { h += '<h2 style="margin-top:10px">Rejections</h2><table>'; S.rejections.forEach(r => { h += '<tr><td>' + esc(r.at) + '</td><td>' + esc(r.bot) + '</td><td>' + esc(r.bundle_id) + '</td><td>' + esc(r.operation) + '</td><td>' + esc(r.reason) + '</td></tr>'; }); h += '</table>'; }
  h += '</section>';
  h += '<section><h2>' + T.tokens + '</h2><table><tr><th>ID</th><th>Bot</th><th>Kind</th><th>State</th><th>Apps</th><th>Permissions</th><th>Created</th><th>Expires</th><th></th></tr>';
  S.tokens.forEach(t => { h += '<tr><td>' + esc(t.id) + '</td><td>' + esc(t.bot) + '</td><td>' + esc(t.kind) + '</td><td>' + esc(t.state) + '</td><td>' + esc((t.apps || []).join(", ") || "*") + '</td><td>' +
    esc((t.permissions || []).join(", ")) + '</td><td>' + esc(t.created_at) + '</td><td>' + esc(t.expires_at) + '</td><td>' + (t.state === "active" ? '<button class="danger" onclick="act(\'token-revoke\', {id: \'' + esc(t.id) + '\'})">' + T.revoke + '</button>' : '') + '</td></tr>'; });
  h += '</table><div class="row"><div>' + inp("t_bot", "Bot", "") + '</div><div>' + inp("t_apps", "Applications (comma separated, empty all)", "") + '</div><div>' + inp("t_exp", "Expires (YYYY-MM-DD)", "") + '</div></div><div>';
  S.permissions.forEach(p => { h += '<label style="display:inline-block;margin-right:10px"><input type="checkbox" class="tperm" value="' + p + '" style="width:auto" checked> ' + p + '</label>'; });
  h += '</div><button onclick="createToken()">' + T.generate + '</button><div id="tokenOnce"></div></section>';
  h += '<section><h2>' + T.held + '</h2>' + (S.held_packages.length ? S.held_packages.map(n => '<div>' + esc(n) + ' <button class="sec" onclick="act(\'held-approve\', {names: [' + JSON.stringify(n).replace(/"/g, '&quot;') + ']})">' + T.approve + '</button></div>').join("") +
    '<button onclick="act(\'held-approve\', {})">' + T.approve + ' all</button>' : '<p class="muted">0</p>') + '</section>';
  h += '<section><h2>' + T.diag + '</h2><button onclick="diag()">' + T.run + '</button><pre id="diagOut"></pre></section>';
  document.getElementById("root").innerHTML = h;
}
async function load(){ S = await api("/api/settings"); render(); }
function saveGeneral(){
  act("save", {app_store_connect: {key_path: v("key_path"), key_id: v("key_id"), issuer_id: v("issuer_id"), app_id: v("app_id")},
    general: {platform: v("platform"), canary_group: v("canary_group"), fleet_group: v("fleet_group"), inbox_workers: v("inbox_workers"),
      processing_timeout_minutes: v("processing_timeout_minutes"), poll_seconds: v("poll_seconds"), api_port: v("api_port")},
    license: {offering_mode: v("offering_mode"), commercial_license_path: v("commercial_license_path")}, language: v("language")});
}
function saveStorage(i){
  const app = S.apps[i], fields = {}, secrets = {};
  document.querySelectorAll('[id^="f_' + i + '_"]').forEach(e => { fields[e.id.slice(("f_" + i + "_").length)] = e.value; });
  document.querySelectorAll('[id^="s_' + i + '_"]').forEach(e => { if (e.value) secrets[e.id.slice(("s_" + i + "_").length)] = e.value; });
  act("storage-save", {bundle_id: app.bundle_id, mode: v("m_" + i), provider: v("p_" + i), fields, secrets});
}
function saveXcode(i){
  const app = S.apps[i], x = {};
  S.xcode_fields.forEach(k => { x[k] = v("x_" + i + "_" + k); });
  act("app-save", Object.assign({bundle_id: app.bundle_id, app_id: app.app_id, name: app.name, platform: app.platform, canary_group: app.canary_group, fleet_group: app.fleet_group}, {xcode: x}));
}
async function loadFunc(i){ try { const j = await api("/api/settings/functionality-read", {bundle_id: S.apps[i].bundle_id}); document.getElementById("fn_" + i).value = JSON.stringify(j.functionality, null, 2); } catch (e) { msg(String(e.message), true); } }
function saveFunc(i){ try { act("functionality-save", {bundle_id: S.apps[i].bundle_id, functionality: JSON.parse(v("fn_" + i) || "{}")}); } catch (e) { msg("Invalid JSON", true); } }
async function assignBot(){ const j = await act("assign", {bundle_id: v("as_bundle"), bot: v("as_bot")}); if (j) document.getElementById("assignOnce").innerHTML = '<div class="once">' + T.once + '<br>' + esc(j.assignment.token) + '</div>'; }
async function createToken(){
  const perms = Array.from(document.querySelectorAll(".tperm")).filter(e => e.checked).map(e => e.value);
  const apps = v("t_apps").split(",").map(s => s.trim()).filter(Boolean);
  const j = await act("token-create", {bot: v("t_bot"), apps, permissions: perms, expires: v("t_exp")});
  if (j) document.getElementById("tokenOnce").innerHTML = '<div class="once">' + T.once + '<br>' + esc(j.token.token) + '</div>';
}
async function diag(){ try { const j = await api("/api/settings/diagnostics", {}); document.getElementById("diagOut").textContent = j.report; } catch (e) { msg(String(e.message), true); } }
load().catch(e => msg(String(e.message), true));
</script></body></html>
"""


def render(lang: str, csrf: str) -> str:
    return PAGE.replace("__LANG__", "es" if lang == "es" else "en").replace("__CSRF__", json.dumps(csrf or ""))
