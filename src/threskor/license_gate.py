"""Local license gate.

This module is isolated: if it fails for an unexpected reason, personal use keeps working and the
failure is reported, but a declared service offering is refused until the check works again.

Rules it enforces:
1. Use for your own apps and your own bots is free and always allowed.
2. Offering Threskor as a service to other people or companies, or selling or reselling it,
   needs a commercial license issued by Macrodark.
3. When a service offering is declared without a valid commercial license, that mode is blocked
   and the event is recorded in a local log file.

Privacy: this module works only on this computer. It makes no network calls, collects no personal
data and sends nothing anywhere. It reads only the configuration and the license file the user names.
"""

import base64
import datetime
import json
import os

from . import config as config_mod

OWN_USE = "own_use"
SERVICE = "service_to_others"
MODES = (OWN_USE, SERVICE)

# Public key used to verify commercial licenses (format to be defined by the owner).
# It is empty until the owner sets up commercial licensing. While it is empty, no commercial
# license can be accepted, and personal use is not affected.
LICENSE_PUBLIC_KEY_PEM = ""


def _record(event: str, detail: str) -> None:
    try:
        config_mod.ensure_home()
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with open(config_mod.license_log_path(), "a", encoding="utf-8") as fh:
            fh.write("%s %s %s\n" % (stamp, event, detail))
    except OSError:
        pass


def _verify_signature(payload: bytes, signature: bytes) -> bool:
    if not LICENSE_PUBLIC_KEY_PEM:
        return False
    # Reserved for a signature check with the openssl program once the owner publishes the key.
    return False


def check_commercial_license(path: str) -> tuple[bool, str]:
    if not path:
        return False, "no commercial license file is configured"
    path = os.path.expanduser(path)
    if not os.path.isfile(path):
        return False, "the commercial license file was not found"
    try:
        with open(path, "r", encoding="utf-8") as fh:
            doc = json.load(fh)
        payload = base64.b64decode(doc["payload"])
        signature = base64.b64decode(doc["signature"])
    except Exception:
        return False, "the commercial license file cannot be read"
    if not _verify_signature(payload, signature):
        return False, "the commercial license could not be verified"
    return True, "commercial license verified"


def evaluate(cfg: dict) -> dict:
    """Return a decision. Never raises; unexpected errors fail closed only for service mode."""
    try:
        mode = str(cfg.get("offering_mode", OWN_USE) or OWN_USE).strip().lower()
        if mode == OWN_USE:
            return {"allowed": True, "mode": OWN_USE, "reason": "personal use is free"}
        if mode != SERVICE:
            _record("BLOCKED", "unknown offering mode")
            return {
                "allowed": False,
                "mode": mode,
                "reason": "unknown offering mode; use own_use or service_to_others",
            }
        ok, reason = check_commercial_license(str(cfg.get("commercial_license_path", "")))
        if ok:
            return {"allowed": True, "mode": SERVICE, "reason": reason}
        _record("BLOCKED", "service offering without a valid commercial license: " + reason)
        return {"allowed": False, "mode": SERVICE, "reason": reason}
    except Exception as exc:  # isolation: report, do not crash the rest
        mode = str(cfg.get("offering_mode", OWN_USE) or OWN_USE).strip().lower()
        if mode == OWN_USE:
            return {"allowed": True, "mode": OWN_USE, "reason": "personal use is free"}
        _record("BLOCKED", "license check failed: " + exc.__class__.__name__)
        return {"allowed": False, "mode": mode, "reason": "the license check failed"}
