"""Per project sub API of Threskor. Each project has its own port, on 127.0.0.1 only.

The sub API is the exclusive channel of the bot assigned to that application. It starts when a
bot takes the application and stops when the bot releases it or the owner reassigns it. It
accepts only a valid token of the assigned bot, and every operation passes the assignment lock.

It never returns App Store Connect keys or provider secrets. Configuration answers only say
whether each value is present.
"""

import json
import os
from http.server import ThreadingHTTPServer  # noqa: F401
import subprocess
import sys
import time

from . import api_common, assignments, bot_tokens, config as config_mod, filelock, project_docs
from .errors import ConfigError, ThreskorError

PORT_START = 8800
PORT_END = 8999
SCHEMA = 1


def ports_path() -> str:
    return os.path.join(config_mod.home_dir(), "project_ports.json")


def load_ports() -> dict:
    try:
        with open(ports_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict) and isinstance(data.get("projects"), dict):
            return data
    except (OSError, ValueError):
        pass
    return {"schema": SCHEMA, "projects": {}}


def _save_ports(data: dict) -> None:
    config_mod.ensure_home()
    data["schema"] = SCHEMA
    filelock.write_json_atomic(ports_path(), data, mode=0o600)


def _port_free(port: int) -> bool:
    if port == api_common.MONITOR_PORT:
        return False
    # Bind the same way the sub API binds (without address reuse), so a port that is taken is
    # detected as taken on macOS as well as on Linux.
    try:
        srv = api_common.ApiServer((api_common.LOOPBACK, port), api_common.JsonHandler)
    except OSError:
        return False
    srv.server_close()
    return True


def _pid_alive(pid) -> bool:
    try:
        pid = int(pid)
        if pid <= 0:
            return False
        os.kill(pid, 0)
        return True
    except (OSError, TypeError, ValueError):
        return False


def _choose_port(data: dict, bundle_id: str) -> int:
    current = data["projects"].get(bundle_id) or {}
    used = {int(v.get("port")) for k, v in data["projects"].items()
            if k != bundle_id and isinstance(v, dict) and str(v.get("port", "")).isdigit()}
    try:
        general = int(config_mod.load().get("api_port") or 8770)
    except Exception:
        general = 8766
    used.add(general)
    if str(current.get("port", "")).isdigit():
        p = int(current["port"])
        if p not in used and _port_free(p):
            return p
    for p in api_common.free_port_candidates(PORT_START, PORT_END, used):
        if _port_free(p):
            return p
    raise ConfigError("No free port is available for the project sub API.")


def _src_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _spawn(bundle_id: str, port: int):
    env = dict(os.environ)
    env.pop("THRESKOR_BOT_TOKEN", None)
    env["PYTHONPATH"] = _src_root() + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    log = open(os.devnull, "wb")
    try:
        return subprocess.Popen(
            [sys.executable, "-m", "threskor.project_api", "serve", bundle_id, str(port)],
            env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
            cwd=config_mod.home_dir())
    finally:
        log.close()


def start_for(bundle_id: str) -> dict:
    """Start the sub API of one project in its own process. Never raises to the caller."""
    try:
        bundle_id = project_docs.safe_name(bundle_id)
        config_mod.ensure_home()
        with filelock.locked(ports_path()):
            data = load_ports()
            entry = data["projects"].get(bundle_id) or {}
            if entry.get("pid") and _pid_alive(entry.get("pid")) and _serving(entry.get("port")):
                return {"started": True, "already_running": True, "port": entry.get("port"), "pid": entry.get("pid")}
            port = _choose_port(data, bundle_id)
            proc = _spawn(bundle_id, port)
            data["projects"][bundle_id] = {"port": port, "pid": proc.pid, "started_at": assignments.now()}
            _save_ports(data)
        tried = {port}
        for _attempt in range(20):
            for _ in range(100):
                if _serving(port):
                    return {"started": True, "port": port, "pid": proc.pid}
                if proc.poll() is not None:
                    break
                time.sleep(0.05)
            if proc.poll() is None:
                break
            with filelock.locked(ports_path()):
                data = load_ports()
                nxt = None
                for p in api_common.free_port_candidates(PORT_START, PORT_END, tried):
                    if p not in tried and _port_free(p):
                        nxt = p
                        break
                if nxt is None:
                    break
                port = nxt
                tried.add(port)
                proc = _spawn(bundle_id, port)
                data["projects"][bundle_id] = {"port": port, "pid": proc.pid, "started_at": assignments.now()}
                _save_ports(data)
        return {"started": False, "port": port, "pid": proc.pid, "error": "the sub API did not start"}
    except Exception as exc:
        return {"started": False, "error": str(exc) if isinstance(exc, ThreskorError) else exc.__class__.__name__}


def _serving(port) -> bool:
    try:
        return not _port_free(int(port))
    except (TypeError, ValueError):
        return False


def stop_for(bundle_id: str) -> dict:
    try:
        with filelock.locked(ports_path()):
            data = load_ports()
            entry = data["projects"].get(bundle_id)
            if not isinstance(entry, dict):
                return {"stopped": True, "was_running": False}
            pid = entry.get("pid")
            if pid and _pid_alive(pid):
                try:
                    os.kill(int(pid), 15)
                except OSError:
                    pass
                for _ in range(60):
                    if not _pid_alive(pid):
                        break
                    time.sleep(0.05)
            entry["pid"] = 0
            entry["stopped_at"] = assignments.now()
            _save_ports(data)
        return {"stopped": True, "was_running": bool(pid)}
    except Exception as exc:
        return {"stopped": False, "error": exc.__class__.__name__}


def status() -> list:
    data = load_ports()
    out = []
    for b, e in sorted(data["projects"].items()):
        if isinstance(e, dict):
            running = bool(e.get("pid")) and _pid_alive(e.get("pid")) and _serving(e.get("port"))
            out.append({"bundle_id": b, "port": e.get("port"), "running": running,
                        "host": api_common.LOOPBACK})
    return out


def ensure_running() -> list:
    """Restart the sub APIs of applications that are held, for example after a restart."""
    results = []
    for a in assignments.list_assignments():
        if a["state"] == "held":
            results.append(dict(start_for(a["bundle_id"]), bundle_id=a["bundle_id"]))
    for a in assignments.list_assignments():
        if a["state"] != "held":
            entry = load_ports()["projects"].get(a["bundle_id"]) or {}
            if entry.get("pid") and _pid_alive(entry.get("pid")):
                stop_for(a["bundle_id"])
    return results


def credentials_presence() -> dict:
    cfg = config_mod.load()
    key_path = os.path.expanduser(str(cfg.get("key_path") or ""))
    return {
        "key_path_present": bool(key_path) and os.path.isfile(key_path),
        "key_id_present": bool(cfg.get("key_id")),
        "issuer_id_present": bool(cfg.get("issuer_id")),
    }


def app_settings_presence(bundle_id: str) -> dict:
    from . import apps as apps_mod, storage_sync

    cfg = config_mod.load()
    s = apps_mod.settings_for(cfg, bundle_id)
    out = {"bundle_id": bundle_id, "app_id_present": bool(s.get("app_id")), "name": s.get("name", ""),
           "canary_group": s.get("canary_group"), "fleet_group": s.get("fleet_group"),
           "platform": s.get("platform"), "app_store_connect": credentials_presence()}
    try:
        st = storage_sync.safe_app_storage(bundle_id)
        out["storage"] = {"mode": st.get("mode"), "provider": st.get("provider"),
                          "secrets_present": st.get("secrets_present", {})}
    except Exception as exc:
        out["storage"] = {"error": exc.__class__.__name__}
    return out


def _mock_flag(cfg, body_or_query):
    """Real calls happen only when the owner authorized real TestFlight uploads, credentials are
    present and the caller asks for real mode. Otherwise the local mock backend is used."""
    wants_real = str(body_or_query or "").lower() in ("real", "false", "0")
    if wants_real and cfg.get("real_upload_authorized") is True and all(credentials_presence().values()):
        return []
    return ["--mock"]


class ProjectHandler(api_common.JsonHandler):
    def _bundle(self):
        return self.server.bundle_id

    def _guarded(self, ident, permission, operation, fn):
        with assignments.guard(self._bundle(), permission, operation, ident=ident):
            return fn()

    def _dispatch(self, method):
        if not host_ok_local(self):
            self.send_json(403, {"ok": False, "code": "FORBIDDEN_HOST"})
            return
        path, query = self.parsed()
        ident = self.identity()
        if not ident.get("valid"):
            assignments.record_rejection("", self._bundle(), "sub_api " + path, "bad_token")
            self.unauthorized()
            return
        try:
            body = self.read_body() if method == "POST" else {}
        except ValueError as exc:
            self.send_json(400, {"ok": False, "code": "BAD_REQUEST", "message": {"en": str(exc), "es": str(exc)}})
            return
        bundle = self._bundle()
        try:
            result = self._route(method, path, query, body, ident, bundle)
            if result is None:
                self.send_json(404, {"ok": False, "code": "NOT_FOUND"})
                return
            self.send_json(200, result)
        except Exception as exc:
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            code, payload = api_common.error_payload(exc)
            self.send_json(code, payload)

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def _route(self, method, path, query, body, ident, bundle):
        from . import monitor_stats, registry

        cfg = config_mod.load()
        mock = lambda src: _mock_flag(cfg, src.get("mode"))  # noqa: E731
        if method == "GET" and path == "/":
            return self._guarded(ident, "", "project_info", lambda: {
                "ok": True, "project": bundle, "bot": ident["bot"], "port": self.server.server_address[1]})
        if method == "GET" and path == "/functionality":
            return self._guarded(ident, "", "read_functionality", lambda: {"ok": True, "functionality": project_docs.read(bundle)})
        if method == "POST" and path == "/functionality":
            return self._guarded(ident, "configure", "write_functionality",
                                 lambda: {"ok": True, "functionality": project_docs.write(bundle, body.get("functionality", body))})
        if method == "GET" and path == "/status":
            def status_op():
                builds = [b for b in registry.load()["builds"] if b.get("bundle_id") == bundle]
                return {"ok": True, "bundle_id": bundle, "builds": builds}
            return self._guarded(ident, "status", "read_status", status_op)
        if method == "GET" and path == "/progress":
            return self._guarded(ident, "status", "read_progress",
                                 lambda: {"ok": True, "bundle_id": bundle, "detail": monitor_stats.detail(bundle)})
        if method == "GET" and path == "/config":
            return self._guarded(ident, "configure", "read_config", lambda: {"ok": True, "config": app_settings_presence(bundle)})
        if method == "POST" and path == "/config":
            def configure():
                argv = ["configure", "--non-interactive"]
                for key, flag in (("key_path", "--key-path"), ("key_id", "--key-id"), ("issuer_id", "--issuer-id")):
                    if body.get(key):
                        argv += [flag, str(body[key])]
                res = api_common.run_cli(argv, ident) if len(argv) > 2 else {"exit_code": 0, "output": "", "error": ""}
                if body.get("app_id") or body.get("name"):
                    argv2 = ["apps", "add", bundle]
                    if body.get("app_id"):
                        argv2 += ["--app-id", str(body["app_id"])]
                    if body.get("name"):
                        argv2 += ["--name", str(body["name"])]
                    res = api_common.run_cli(argv2, ident)
                return {"ok": res["exit_code"] == 0, "result": res, "config": app_settings_presence(bundle)}
            return self._guarded(ident, "configure", "configure", configure)
        if method == "POST" and path == "/verify":
            return self._guarded(ident, "verify", "verify", lambda: _wrap(api_common.run_cli(["verify", str(body.get("package", ""))], ident)))
        if method == "POST" and path == "/build":
            def build():
                x = body.get("xcode") if isinstance(body.get("xcode"), dict) else {}
                saved = ((config_mod.find_app(cfg, bundle) or {}).get("xcode") or {})
                get = lambda k, d="": str(x.get(k) or saved.get(k) or d)  # noqa: E731
                argv = ["build", get("project"), "--scheme", get("scheme")]
                for key, flag, default in (("configuration", "--configuration", "Release"), ("destination", "--destination", "generic/platform=iOS"),
                                           ("export_options", "--export-options", ""), ("export_method", "--export-method", "app-store-connect"),
                                           ("team_id", "--team-id", ""), ("output", "--output", "")):
                    v = get(key, default)
                    if v:
                        argv += [flag, v]
                return _wrap(api_common.run_cli(argv, ident))
            return self._guarded(ident, "build", "build", build)
        if method == "POST" and path == "/deliver":
            def deliver():
                pkg = str(body.get("package", ""))
                got = _package_bundle(pkg)
                if got and got != bundle:
                    raise ConfigError("The package belongs to %s, not to this project." % got)
                return _wrap(api_common.run_cli(["deliver", pkg] + mock(body), ident))
            return self._guarded(ident, "deliver", "deliver_testflight_upload", deliver)
        if method == "POST" and path in ("/canary", "/smoke", "/release", "/rollback"):
            op = path[1:]
            perm = "deliver" if op != "smoke" else "deliver"
            def lifecycle():
                argv = [op, bundle, str(body.get("build", ""))]
                if op == "smoke":
                    argv.append(str(body.get("result", "")))
                    if body.get("note"):
                        argv += ["--note", str(body["note"])]
                else:
                    argv += mock(body)
                return _wrap(api_common.run_cli(argv, ident))
            return self._guarded(ident, perm, op, lifecycle)
        if method == "POST" and path == "/appstore/prepare":
            def prepare():
                return _wrap(api_common.run_cli(["appstore-prepare", bundle, str(body.get("build", ""))] + mock(body), ident))
            return self._guarded(ident, "deliver", "appstore_prepare", prepare)
        if path == "/testers":
            if method == "GET":
                return self._guarded(ident, "testers", "testers_list", lambda: _wrap(api_common.run_cli(
                    ["testers", "list", "--bundle-id", bundle, "--json"] + mock({"mode": (query.get("mode") or [""])[0]}), ident)))
            if method == "POST":
                def testers_op():
                    action = str(body.get("action", "list"))
                    argv = ["testers", action, "--bundle-id", bundle] + mock(body)
                    if body.get("email"):
                        argv.append(str(body["email"]))
                    if body.get("group"):
                        argv += ["--group", str(body["group"])]
                    return _wrap(api_common.run_cli(argv, ident))
                return self._guarded(ident, "testers", "testers", testers_op)
        if path == "/storage":
            if method == "GET":
                return self._guarded(ident, "storage", "storage_show", lambda: _wrap(api_common.run_cli(
                    ["storage", "show", bundle, "--json"], ident)))
            if method == "POST":
                def storage_op():
                    argv = ["storage", "set", bundle, "--mode", str(body.get("mode", "mac")), "--json"]
                    if body.get("provider"):
                        argv += ["--provider", str(body["provider"])]
                    for k, v in (body.get("fields") or {}).items():
                        argv += ["--field", "%s=%s" % (k, v)]
                    for k, v in (body.get("secrets") or {}).items():
                        argv += ["--secret", "%s=%s" % (k, v)]
                    return _wrap(api_common.run_cli(argv, ident))
                return self._guarded(ident, "storage", "storage_set", storage_op)
        if method == "POST" and path == "/release-app":
            out = assignments.release(bundle, bot_identity=ident, saved_state=body.get("saved_state"))
            return {"ok": True, "result": out}
        return None


def host_ok_local(handler) -> bool:
    return api_common.host_ok(handler)


def _wrap(res: dict) -> dict:
    return {"ok": res["exit_code"] == 0, "result": res}


def _package_bundle(folder: str) -> str:
    try:
        from . import package_check
        return package_check.read_ipa_info(package_check.find_ipa(folder)).get("bundle_id") or ""
    except Exception:
        return ""


def serve(bundle_id: str, port: int) -> int:
    bundle_id = project_docs.safe_name(bundle_id)
    server = api_common.ApiServer((api_common.LOOPBACK, int(port)), ProjectHandler)
    server.bundle_id = bundle_id

    try:
        server.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) == 3 and argv[0] == "serve":
        return serve(argv[1], int(argv[2]))
    return 2


if __name__ == "__main__":
    sys.exit(main())
