"""General bot API of Threskor: projects, assignments and tokens, on 127.0.0.1 and its own port.

Bots authenticate with a bearer token. The general API lets a bot create a new project, take a
free application, list the applications it holds, release its application and learn the port of
its project sub API. The owner manages tokens and assignments from settings or the terminal.
There is no API dedicated to any specific bot.
"""

import os

from . import api_common, assignments, config as config_mod, project_api

DEFAULT_PORT = 8770


def general_port(cfg=None) -> int:
    cfg = cfg or config_mod.load()
    try:
        port = int(cfg.get("api_port") or DEFAULT_PORT)
    except (TypeError, ValueError):
        port = DEFAULT_PORT
    return port if port != api_common.MONITOR_PORT else DEFAULT_PORT


def _port_of(bundle_id: str):
    for p in project_api.status():
        if p["bundle_id"] == bundle_id:
            return {"port": p["port"], "running": p["running"], "host": p["host"]}
    return None


class GeneralHandler(api_common.JsonHandler):
    def _dispatch(self, method):
        if not api_common.host_ok(self):
            self.send_json(403, {"ok": False, "code": "FORBIDDEN_HOST"})
            return
        path, query = self.parsed()
        ident = self.identity()
        if not ident.get("valid"):
            assignments.record_rejection("", "", "general_api " + path, "bad_token")
            self.unauthorized()
            return
        try:
            body = self.read_body() if method == "POST" else {}
        except ValueError as exc:
            self.send_json(400, {"ok": False, "code": "BAD_REQUEST", "message": {"en": str(exc), "es": str(exc)}})
            return
        try:
            result = self._route(method, path, body, ident)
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

    def _route(self, method, path, body, ident):
        if method == "GET" and path == "/bot/v1/status":
            return {"ok": True, "bot": ident["bot"], "token_kind": ident.get("kind"),
                    "held": assignments.check_read_all_for(ident)}
        if method == "POST" and path == "/bot/v1/projects":
            out = assignments.create_project(ident, str(body.get("bundle_id", "")), str(body.get("name", "")))
            return {"ok": True, "project": _public_assignment(out)}
        if method == "GET" and path == "/bot/v1/projects":
            mine = []
            for a in assignments.list_assignments():
                if a["state"] == "held" and a["bot"] == ident["bot"]:
                    mine.append(dict(a, sub_api=_port_of(a["bundle_id"])))
            return {"ok": True, "projects": mine}
        if method == "POST" and path == "/bot/v1/take":
            out = assignments.take(ident, str(body.get("bundle_id", "")))
            return {"ok": True, "project": _public_assignment(out)}
        parts = path.split("/")
        if len(parts) == 6 and parts[1:4] == ["bot", "v1", "projects"] and parts[5] == "release" and method == "POST":
            out = assignments.release(parts[4], bot_identity=ident, saved_state=body.get("saved_state"))
            return {"ok": True, "result": {k: v for k, v in out.items() if k != "project_api"}}
        if len(parts) == 5 and parts[1:4] == ["bot", "v1", "projects"] and method == "GET":
            bundle = parts[4]
            with assignments.guard(bundle, "", "read_assignment", ident=ident):
                a = [x for x in assignments.list_assignments() if x["bundle_id"] == bundle]
                return {"ok": True, "assignment": a[0] if a else None, "sub_api": _port_of(bundle)}
        return None


def _public_assignment(out: dict) -> dict:
    """The new project token is returned once to the bot that received the assignment."""
    return {"bundle_id": out["bundle_id"], "bot": out["bot"], "project_token": out["token"],
            "project_token_id": out["token_id"], "revoked_token_ids": out.get("revoked_token_ids", []),
            "sub_api": _port_of(out["bundle_id"]), "project_api_started": bool((out.get("project_api") or {}).get("started"))}


def make_server(port: int | None = None, host: str = api_common.LOOPBACK):
    if host != api_common.LOOPBACK:
        raise ValueError("The bot API listens only on 127.0.0.1.")
    return api_common.ApiServer((host, general_port() if port is None else int(port)), GeneralHandler)


def serve(port: int | None = None, say=print) -> int:
    server = make_server(port)
    try:
        project_api.ensure_running()
    except Exception:
        pass
    say("Threskor general bot API: http://127.0.0.1:%d/" % server.server_address[1])
    say("It listens only on this computer. Press Control C to stop it.")

    try:
        server.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
