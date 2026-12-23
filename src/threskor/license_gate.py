"""Local license gate.

This module is isolated: if it fails for an unexpected reason, personal use keeps working and the
failure is reported, but a declared service offering is refused until the check works again.

Rules it enforces:
1. Use for your own apps and your own bots is free and always allowed.
2. Offering Threskor as a service to other people or companies, or selling or reselling it,
   needs a commercial license issued by Macrodark.
3. When a service offering is declared without a valid commercial license, that mode is blocked
   and the event is recorded in a local log file.

Proposed commercial license verification format (proposal pending owner definition):
1. Public key: base64 encoded raw FIPS 204 ML DSA public key bytes placed in
   LICENSE_PUBLIC_KEY_MLDSA_B64, with parameter set in LICENSE_MLDSA_VARIANT
   (ML DSA 44, ML DSA 65, or ML DSA 87; inferred from key size if empty).
2. License file: JSON object with base64 encoded "payload" and "signature" fields, and an
   optional base64 encoded "context" field (empty bytes by default).
While LICENSE_PUBLIC_KEY_MLDSA_B64 is empty, no commercial license is accepted and personal use
is unaffected.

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

# Public keys used to verify commercial licenses (proposal pending owner definition).
# Both remain empty until the owner defines the commercial license format and publishes an
# official public key. While empty, no commercial license can be accepted, and personal use
# is not affected.
LICENSE_PUBLIC_KEY_PEM = ""
LICENSE_PUBLIC_KEY_MLDSA_B64 = ""
LICENSE_MLDSA_VARIANT = "ML-DSA-65"
LICENSE_MLDSA_CONTEXT = b""


def _record(event: str, detail: str) -> None:
    try:
        config_mod.ensure_home()
        path = config_mod.license_log_path()
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.chmod(path, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as fh:
                fh.write("%s %s %s\n" % (stamp, event, detail))
        except BaseException:
            try:
                os.close(fd)
            except OSError:
                pass
            raise
    except OSError:
        pass


def _verify_signature(payload: bytes, signature: bytes, context: bytes = b"") -> bool:
    """Verify a commercial license signature with ML DSA when an owner key is configured.

    Isolated behind an exception boundary so any failure in the ML DSA module only rejects
    the commercial license and never crashes the rest of Threskor or blocks personal use.
    """
    if not LICENSE_PUBLIC_KEY_MLDSA_B64:
        return False
    try:
        pk = base64.b64decode(LICENSE_PUBLIC_KEY_MLDSA_B64, validate=True)
        from . import mldsa as mldsa_mod

        variant = LICENSE_MLDSA_VARIANT or None
        return bool(mldsa_mod.verify(pk, payload, signature, context=context, variant=variant))
    except Exception:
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
        if not isinstance(doc, dict):
            return False, "the commercial license file cannot be read"
        payload = base64.b64decode(doc["payload"], validate=True)
        signature = base64.b64decode(doc["signature"], validate=True)
        if "context" in doc and doc["context"] is not None:
            context = base64.b64decode(doc["context"], validate=True)
        else:
            context = LICENSE_MLDSA_CONTEXT
    except Exception:
        return False, "the commercial license file cannot be read"
    if not _verify_signature(payload, signature, context=context):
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
