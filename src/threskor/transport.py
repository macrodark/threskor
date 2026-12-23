"""HTTP transport used only for calls the user directs to App Store Connect.

Allowed destinations:
1. The App Store Connect API host, api.appstoreconnect.apple.com, over HTTPS, with the user's token.
2. The upload addresses that App Store Connect returns in its own upload operations, over HTTPS.

No other host is contacted. There is no telemetry, no analytics and no reporting.
"""

import json
import urllib.error
import urllib.request
from urllib.parse import urlparse

from .errors import AppleError

API_HOST = "api.appstoreconnect.apple.com"
API_BASE = "https://" + API_HOST


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise AppleError("Unexpected redirect from App Store Connect was refused.")


_opener = urllib.request.build_opener(NoRedirect)


def _check_url(url: str, api_call: bool) -> None:
    parts = urlparse(url)
    if parts.scheme != "https":
        raise AppleError("Only HTTPS connections are allowed.")
    if api_call and parts.hostname != API_HOST:
        raise AppleError("API calls may only go to App Store Connect.")


def api_request(method: str, path: str, token: str, body: dict | None = None) -> dict:
    url = path if path.startswith("https://") else API_BASE + path
    _check_url(url, api_call=True)
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("Accept", "application/json")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with _opener.open(req, timeout=60) as resp:
            raw = resp.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            payload = json.loads(exc.read().decode("utf-8"))
            detail = "; ".join(
                (e.get("title", "") + ": " + e.get("detail", "")).strip(": ") for e in payload.get("errors", [])
            )
        except Exception:
            detail = ""
        raise AppleError("App Store Connect answered HTTP %d. %s" % (exc.code, detail[:400]))
    except urllib.error.URLError as exc:
        raise AppleError("Could not reach App Store Connect: %s" % exc.reason)


def put_part(url: str, method: str, headers: list, chunk: bytes) -> None:
    _check_url(url, api_call=False)
    req = urllib.request.Request(url, data=chunk, method=(method or "PUT").upper())
    for h in headers or []:
        if h.get("name"):
            req.add_header(h["name"], h.get("value", ""))
    try:
        with _opener.open(req, timeout=600) as resp:
            resp.read()
    except urllib.error.HTTPError as exc:
        raise AppleError("Uploading a part of the build failed with HTTP %d." % exc.code)
    except urllib.error.URLError as exc:
        raise AppleError("Uploading a part of the build failed: %s" % exc.reason)
