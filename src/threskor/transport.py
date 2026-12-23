"""HTTP transport used for calls the user directs to App Store Connect or to their own
configured storage provider.

Allowed destinations:
1. The App Store Connect API host, api.appstoreconnect.apple.com, over HTTPS, with the user's token.
2. Upload addresses on Apple domains returned by App Store Connect in its own upload operations, over HTTPS.
3. Official HTTPS hosts of the customer's own configured storage provider (only when the
   application uses server or dual mode).

No other host is contacted. There is no telemetry, no analytics and no reporting.
"""

import json
import os
import urllib.error
import urllib.request
from urllib.parse import urlparse

from . import storage_catalog
from .errors import AppleError, StorageError

API_HOST = "api.appstoreconnect.apple.com"
API_BASE = "https://" + API_HOST
UPLOAD_HOST_SUFFIX = ".apple.com"
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise AppleError("Unexpected redirect from remote server was refused.")


_opener = urllib.request.build_opener(NoRedirect)


def _is_apple_upload_host(host: str) -> bool:
    if not host:
        return False
    if host == API_HOST:
        return True
    return host.endswith(UPLOAD_HOST_SUFFIX) and len(host) > len(UPLOAD_HOST_SUFFIX)


def _check_url(url: str, api_call: bool) -> None:
    if not url or any(ch.isspace() for ch in url):
        raise AppleError("The request address is not valid.")
    parts = urlparse(url)
    if parts.scheme != "https":
        raise AppleError("Only HTTPS connections are allowed.")
    if parts.username is not None or parts.password is not None:
        raise AppleError("Credentials inside the request address are not allowed.")
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        raise AppleError("The request address has no host.")
    if api_call:
        if host != API_HOST:
            raise AppleError("API calls may only go to App Store Connect.")
    else:
        if not _is_apple_upload_host(host):
            raise AppleError("Build uploads may only go to Apple hosts over HTTPS.")


def _check_provider_url(provider: str, url: str, allow_loopback: bool = False) -> None:
    prov = (provider or "").strip().lower()
    rules = storage_catalog.PROVIDER_HOST_RULES.get(prov)
    if not rules:
        raise StorageError("Unknown storage provider: %s" % provider)
    if not url or any(ch.isspace() for ch in url):
        raise StorageError("The storage provider address is not valid.")
    parts = urlparse(url)
    if parts.username is not None or parts.password is not None:
        raise StorageError("Credentials inside the storage request address are not allowed.")
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        raise StorageError("The storage provider address has no host.")
    loopback_env = os.environ.get("THRESKOR_ALLOW_LOOPBACK_STORAGE") == "1"
    if (allow_loopback or loopback_env) and host in LOOPBACK_HOSTS and parts.scheme in ("http", "https"):
        return
    if parts.scheme != "https":
        raise StorageError("Only HTTPS connections are allowed for storage provider %s." % prov)
    for rule in rules:
        if rule.startswith("."):
            if host.endswith(rule) and len(host) > len(rule):
                return
        elif host == rule:
            return
    raise StorageError("Host %s is not allowed for storage provider %s." % (host, prov))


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


def provider_request(
    provider: str,
    method: str,
    url: str,
    headers: dict | None = None,
    body: bytes | None = None,
    timeout: int = 60,
    allow_loopback: bool = False,
) -> tuple:
    """Perform one HTTP call to the customer's configured storage provider.

    Returns (status_code, response_headers_dict, raw_bytes).
    Raises StorageError on network, redirect or HTTP failure.
    """
    _check_provider_url(provider, url, allow_loopback=allow_loopback)
    req = urllib.request.Request(url, data=body, method=method.upper())
    for k, v in (headers or {}).items():
        if k and v is not None:
            req.add_header(str(k), str(v))
    try:
        with _opener.open(req, timeout=timeout) as resp:
            raw = resp.read()
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            return int(resp.status), resp_headers, raw
    except AppleError as exc:
        raise StorageError(str(exc))
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            detail = ""
        raise StorageError("Storage provider %s answered HTTP %d. %s" % (provider, exc.code, detail))
    except urllib.error.URLError as exc:
        raise StorageError("Could not reach storage provider %s: %s" % (provider, exc.reason))
