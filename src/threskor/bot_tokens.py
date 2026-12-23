"""Bot tokens of Threskor. Isolated module: a failure here never stops other modules.

The owner creates one token per bot from settings or from the terminal. Only a salted hash of
each token is stored, in ~/.threskor/bot_tokens.json with owner only permissions (0600). The
token value itself is returned once, at creation, and is never written to disk or to any log.

Each token carries the bot name, the applications it may work on, its permissions, the creation
time, an optional expiry and its state (active or revoked). Comparison uses hmac.compare_digest.

Every change runs under the shared assignment lock (app_locks.json) so that a token rotation and
the assignment change that causes it are one atomic step.
"""

import datetime
import hashlib
import hmac
import json
import os
import secrets

from . import config as config_mod
from . import filelock

SCHEMA = 1
PERMISSIONS = ("configure", "build", "verify", "deliver", "testers", "apps", "storage", "status", "appstore")
TOKEN_PREFIX = "thk_"


class TokenError(Exception):
    """A token problem. Callers turn it into their own error type."""


def tokens_path() -> str:
    return os.path.join(config_mod.home_dir(), "bot_tokens.json")


def locks_path() -> str:
    return os.path.join(config_mod.home_dir(), "app_locks.json")


def now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_time(value):
    try:
        return datetime.datetime.strptime(str(value), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
    except (TypeError, ValueError):
        return None


def _hash(token: str, salt: str) -> str:
    return hashlib.sha256((salt + ":" + token).encode("utf-8")).hexdigest()


def load() -> dict:
    path = tokens_path()
    if not os.path.exists(path):
        return {"schema": SCHEMA, "tokens": []}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {"schema": SCHEMA, "tokens": [], "unreadable": True}
    if not isinstance(data, dict) or not isinstance(data.get("tokens"), list):
        return {"schema": SCHEMA, "tokens": [], "unreadable": True}
    data["tokens"] = [t for t in data["tokens"] if isinstance(t, dict)]
    return data


def _save(data: dict) -> None:
    config_mod.ensure_home()
    data["schema"] = SCHEMA
    filelock.write_json_atomic(tokens_path(), data, mode=0o600)
    try:
        os.chmod(tokens_path(), 0o600)
    except OSError:
        pass


def _clean_list(values) -> list:
    if isinstance(values, str):
        values = [v for v in values.replace(",", " ").split()]
    out = []
    for v in values or []:
        s = str(v).strip()
        if s and s not in out:
            out.append(s)
    return out


def _clean_permissions(values) -> list:
    items = _clean_list(values)
    if not items or "all" in [i.lower() for i in items]:
        return list(PERMISSIONS)
    bad = [i for i in items if i not in PERMISSIONS]
    if bad:
        raise TokenError("Unknown permission: %s. Allowed: %s" % (", ".join(bad), ", ".join(PERMISSIONS)))
    return items


def _new_record(bot: str, apps, permissions, expires_at: str, kind: str, project: str) -> tuple:
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    salt = secrets.token_hex(16)
    rec = {
        "id": secrets.token_hex(6),
        "bot": bot,
        "apps": _clean_list(apps),
        "permissions": _clean_permissions(permissions),
        "created_at": now(),
        "expires_at": expires_at or "",
        "state": "active",
        "kind": kind,
        "project": project or "",
        "salt": salt,
        "hash": _hash(token, salt),
        "revoked_at": "",
        "revoked_reason": "",
    }
    return token, rec


def public(rec: dict) -> dict:
    """A token record without its salt and hash, safe to show."""
    return {k: rec.get(k) for k in ("id", "bot", "apps", "permissions", "created_at", "expires_at", "state",
                                    "kind", "project", "revoked_at", "revoked_reason")}


def _validate_bot(bot: str) -> str:
    name = str(bot or "").strip()
    if not name or len(name) > 80 or any(c in name for c in "\n\r\t"):
        raise TokenError("The bot name is required and must be at most 80 characters.")
    return name


def _validate_expiry(value: str) -> str:
    value = str(value or "").strip()
    if not value:
        return ""
    if len(value) == 10:
        value += "T23:59:59Z"
    if _parse_time(value) is None:
        raise TokenError("The expiry must be a date like 2027-01-31.")
    return value


def create(bot: str, apps=None, permissions=None, expires_at: str = "") -> dict:
    """Create a general token for a bot. Returns the public record plus the token, shown once."""
    name = _validate_bot(bot)
    expiry = _validate_expiry(expires_at)
    config_mod.ensure_home()
    with filelock.locked(locks_path()):
        data = load()
        token, rec = _new_record(name, apps, permissions, expiry, "general", "")
        data["tokens"].append(rec)
        _save(data)
    out = public(rec)
    out["token"] = token
    return out


def issue_project_token_locked(data: dict, bot: str, bundle_id: str, permissions=None) -> tuple:
    """Create a project token inside an assignment step. The caller holds the assignment lock
    and saves the returned data together with the assignment change."""
    token, rec = _new_record(_validate_bot(bot), [bundle_id], permissions, "", "project", bundle_id)
    data["tokens"].append(rec)
    return token, rec


def revoke_project_tokens_locked(data: dict, bundle_id: str, reason: str) -> list:
    revoked = []
    for rec in data["tokens"]:
        if rec.get("kind") == "project" and rec.get("project") == bundle_id and rec.get("state") == "active":
            rec["state"] = "revoked"
            rec["revoked_at"] = now()
            rec["revoked_reason"] = reason
            revoked.append(rec.get("id"))
    return revoked


def save_locked(data: dict) -> None:
    _save(data)


def revoke(token_id: str) -> dict:
    tid = str(token_id or "").strip()
    with filelock.locked(locks_path()):
        data = load()
        for rec in data["tokens"]:
            if rec.get("id") == tid:
                if rec.get("state") != "revoked":
                    rec["state"] = "revoked"
                    rec["revoked_at"] = now()
                    rec["revoked_reason"] = "revoked by the owner"
                    _save(data)
                return public(rec)
    raise TokenError("No token has the id %s." % tid)


def list_tokens() -> list:
    return [public(t) for t in load()["tokens"]]


def _expired(rec: dict) -> bool:
    exp = rec.get("expires_at")
    if not exp:
        return False
    t = _parse_time(exp)
    return t is not None and datetime.datetime.now(datetime.timezone.utc) > t


def authenticate(token: str) -> dict | None:
    """Return the public record of a valid, active, unexpired token, or None."""
    value = str(token or "").strip()
    if not value or len(value) > 200:
        return None
    found = None
    for rec in load()["tokens"]:
        salt = str(rec.get("salt") or "")
        digest = str(rec.get("hash") or "")
        if salt and digest and hmac.compare_digest(_hash(value, salt), digest):
            found = rec
    if found is None or found.get("state") != "active" or _expired(found):
        return None
    return public(found)


def allows_app(rec: dict, bundle_id: str) -> bool:
    apps = rec.get("apps") or []
    return not apps or "*" in apps or bundle_id in apps


def allows(rec: dict, permission: str) -> bool:
    return permission in (rec.get("permissions") or [])
