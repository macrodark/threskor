"""Shared HTTP helpers for the general bot API and the per project sub APIs.

Standard library only. Every server listens on 127.0.0.1 only.
"""

import contextlib
import io
import json
import os
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import assignments, cli
from .errors import ThreskorError

LOOPBACK = "127.0.0.1"
MONITOR_PORT = 8765
MAX_BODY = 1 << 20


class ApiServer(ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = True


def bearer(handler) -> str:
    auth = (handler.headers.get("Authorization") or "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return (handler.headers.get("X-Threskor-Bot-Token") or "").strip()


def host_ok(handler) -> bool:
    host = (handler.headers.get("Host") or "").split(":", 1)[0].strip("[]").lower()
    return host in ("", "127.0.0.1", "localhost", "::1")


def run_cli(argv, ident) -> dict:
    """Run one command function with a bot identity, capturing its output."""
    out, err = io.StringIO(), io.StringIO()
    with assignments.identity(ident), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = cli.main(list(argv))
        except SystemExit as exc:
            code = int(exc.code or 0) if not isinstance(exc.code, str) else 2
        except ThreskorError as exc:
            err.write("Error: %s\n" % exc)
            code = exc.exit_code
        except Exception as exc:  # isolated: reported as this operation's failure
            err.write("Error: unexpected %s\n" % exc.__class__.__name__)
            code = 1
    return {"exit_code": int(code), "output": out.getvalue()[-20000:], "error": err.getvalue()[-20000:]}


def error_payload(exc) -> tuple:
    if isinstance(exc, assignments.AssignmentRejected):
        return exc.exit_code_http, exc.as_dict()
    if isinstance(exc, ThreskorError):
        return 400, {"ok": False, "code": "ERROR", "exit_code": exc.exit_code,
                     "message": {"en": str(exc), "es": str(exc)}}
    return 500, {"ok": False, "code": "INTERNAL", "message": {"en": "internal error: %s" % exc.__class__.__name__,
                                                              "es": "error interno: %s" % exc.__class__.__name__}}


assignments.AssignmentRejected.exit_code_http = 403


class JsonHandler(BaseHTTPRequestHandler):
    server_version = "Threskor"
    sys_version = ""

    def log_message(self, fmt, *args):
        return

    def send_json(self, code: int, payload) -> None:
        body = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def read_body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ValueError("invalid content length")
        if length <= 0:
            return {}
        if length > MAX_BODY:
            raise ValueError("body too large")
        data = json.loads(self.rfile.read(length).decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("json object required")
        return data

    def parsed(self):
        p = urllib.parse.urlparse(self.path)
        return p.path.rstrip("/") or "/", urllib.parse.parse_qs(p.query)

    def identity(self):
        return assignments.identity_from_token(bearer(self))

    def unauthorized(self):
        self.send_json(401, {"ok": False, "code": assignments.LOCK_CODE, "reason": "bad_token",
                             "message": {"en": assignments.MESSAGES["bad_token"][0],
                                         "es": assignments.MESSAGES["bad_token"][1]}})


def free_port_candidates(start: int, end: int, used) -> list:
    return [p for p in range(start, end + 1) if p != MONITOR_PORT and p not in used]
