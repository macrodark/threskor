"""Assignments of applications to bots, and the lock of one bot per application.

Isolated module. The register lives in ~/.threskor/app_locks.json with owner only permissions
(0600). It records, for each application, the bot that holds it, the project token id, the state
(held or released), the saved state and the times of take and release.

Rules enforced here:
  1. One application has at most one bot at a time.
  2. A bot can take a free application that was never held. An application that was released can
     be picked up by a bot only when the owner allows it, by assigning it from settings or the
     terminal.
  3. Every take, pickup or reassignment issues a new project token and revokes the previous
     project tokens of that application at once, in the same atomic step.
  4. Every operation of a bot on an application, reading or writing, is checked here. The check
     and the operation run under filelock.locked on the register, so a simultaneous reassignment
     never lets the previous bot through.
  5. The terminal, settings and the monitor without a bot identity are the owner and keep access.
  6. A refusal stops only that operation. It is recorded in lock_rejections.jsonl without secrets.
"""

import contextlib
import contextvars
import datetime
import json
import os
import re

from . import bot_tokens
from . import config as config_mod
from . import filelock
from .errors import ThreskorError

SCHEMA = 1
LOCK_CODE = "APP_LOCKED_FOR_OTHER_BOT"
EXIT_LOCKED = 10
BUNDLE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-]{0,154}$")

MESSAGES = {
    "not_assigned": (
        "Refused: the application %s is assigned to another bot, or is not assigned to this bot. "
        "Only the assigned bot or the owner can read or change it.",
        "Rechazado: la aplicacion %s esta asignada a otro bot, o no esta asignada a este bot. "
        "Solo el bot asignado o el dueno pueden leerla o modificarla.",
    ),
    "bad_token": (
        "Refused: the bot token is missing, invalid, expired or revoked.",
        "Rechazado: el token del bot falta, no es valido, vencio o fue revocado.",
    ),
    "no_permission": (
        "Refused: the bot token does not have the permission %s.",
        "Rechazado: el token del bot no tiene el permiso %s.",
    ),
    "app_not_allowed": (
        "Refused: the bot token is not allowed to work on the application %s.",
        "Rechazado: el token del bot no tiene permitido trabajar en la aplicacion %s.",
    ),
    "held_package": (
        "Waiting: the inbox package has no authenticated bot identity. It is kept on hold for the "
        "owner to approve or assign, and it is not lost.",
        "En espera: el paquete de la bandeja no tiene identidad de bot autenticada. Queda en espera "
        "para que el dueno lo apruebe o lo asigne, y no se pierde.",
    ),
}


class AssignmentRejected(ThreskorError):
    """The lock refused one operation of a bot. Other operations continue."""

    exit_code = EXIT_LOCKED

    def __init__(self, reason: str, bundle_id: str = "", detail: str = ""):
        en, es = MESSAGES.get(reason, MESSAGES["not_assigned"])
        if "%s" in en:
            en = en % (detail or bundle_id)
            es = es % (detail or bundle_id)
        self.code = LOCK_CODE
        self.reason = reason
        self.bundle_id = bundle_id
        self.message_en = en
        self.message_es = es
        super().__init__("%s %s | %s" % (LOCK_CODE, en, es))

    def as_dict(self) -> dict:
        return {"ok": False, "code": self.code, "reason": self.reason, "bundle_id": self.bundle_id,
                "message": {"en": self.message_en, "es": self.message_es}}


class AssignmentError(ThreskorError):
    exit_code = 5


# Identity of the current caller. None means the owner (terminal, settings, monitor).
_IDENTITY = contextvars.ContextVar("threskor_bot_identity", default=None)


def current_identity():
    return _IDENTITY.get()


@contextlib.contextmanager
def identity(value):
    token = _IDENTITY.set(value)
    try:
        yield
    finally:
        _IDENTITY.reset(token)


def identity_from_token(token: str) -> dict:
    """Build a bot identity from a token value. An invalid token gives an identity that is
    refused on every application operation."""
    rec = bot_tokens.authenticate(token)
    if rec is None:
        return {"bot": "", "token_id": "", "valid": False, "permissions": [], "apps": [], "kind": ""}
    return {"bot": rec["bot"], "token_id": rec["id"], "valid": True, "permissions": list(rec["permissions"] or []),
            "apps": list(rec["apps"] or []), "kind": rec.get("kind") or "general", "project": rec.get("project") or ""}


def env_identity():
    value = os.environ.get("THRESKOR_BOT_TOKEN", "")
    if value:
        return identity_from_token(value)
    return None


def locks_path() -> str:
    return bot_tokens.locks_path()


def rejections_path() -> str:
    return os.path.join(config_mod.home_dir(), "lock_rejections.jsonl")


def now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def validate_bundle(bundle_id: str) -> str:
    b = str(bundle_id or "").strip()
    if not b or not BUNDLE_RE.match(b) or ".." in b:
        raise AssignmentError("The application identifier is not valid: %s" % (b or "(empty)"))
    return b


def load() -> dict:
    path = locks_path()
    if not os.path.exists(path):
        return {"schema": SCHEMA, "apps": {}}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {"schema": SCHEMA, "apps": {}, "unreadable": True}
    if not isinstance(data, dict) or not isinstance(data.get("apps"), dict):
        return {"schema": SCHEMA, "apps": {}, "unreadable": True}
    return data


def _save(data: dict) -> None:
    config_mod.ensure_home()
    data["schema"] = SCHEMA
    filelock.write_json_atomic(locks_path(), data, mode=0o600)
    try:
        os.chmod(locks_path(), 0o600)
    except OSError:
        pass


def record_rejection(bot: str, bundle_id: str, operation: str, reason: str) -> None:
    try:
        config_mod.ensure_home()
        entry = {"at": now(), "bot": str(bot or "")[:80], "bundle_id": str(bundle_id or "")[:160],
                 "operation": str(operation or "")[:60], "reason": str(reason or "")[:60]}
        path = rejections_path()
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")
    except Exception:
        pass


def rejections(limit: int = 50) -> list:
    try:
        with open(rejections_path(), "r", encoding="utf-8") as fh:
            rows = [json.loads(line) for line in fh if line.strip()]
        return rows[-limit:]
    except (OSError, ValueError):
        return []


def _entry(data: dict, bundle_id: str) -> dict | None:
    e = data["apps"].get(bundle_id)
    return e if isinstance(e, dict) else None


def holder(bundle_id: str) -> str:
    e = _entry(load(), bundle_id)
    if e and e.get("state") == "held":
        return str(e.get("bot") or "")
    return ""


def _start_project_api(bundle_id: str) -> dict:
    try:
        from . import project_api
        return project_api.start_for(bundle_id)
    except Exception as exc:
        return {"started": False, "error": exc.__class__.__name__}


def _stop_project_api(bundle_id: str) -> dict:
    try:
        from . import project_api
        return project_api.stop_for(bundle_id)
    except Exception as exc:
        return {"stopped": False, "error": exc.__class__.__name__}


def _assign_locked(bundle_id: str, bot: str, by: str, permissions=None) -> dict:
    """Change the holder, rotate the project token. Caller holds the lock."""
    locks = load()
    tokens = bot_tokens.load()
    previous = _entry(locks, bundle_id) or {}
    revoked = bot_tokens.revoke_project_tokens_locked(tokens, bundle_id, "application reassigned or taken again")
    token, rec = bot_tokens.issue_project_token_locked(tokens, bot, bundle_id, permissions)
    history = list(previous.get("history") or [])
    history.append({"at": now(), "event": "assigned" if not previous else "reassigned", "bot": bot, "by": by,
                    "previous_bot": previous.get("bot", "") if previous.get("state") == "held" else ""})
    locks["apps"][bundle_id] = {
        "bundle_id": bundle_id,
        "bot": bot,
        "state": "held",
        "token_id": rec["id"],
        "taken_at": now(),
        "released_at": "",
        "saved_state": previous.get("saved_state", {}),
        "history": history[-50:],
    }
    bot_tokens.save_locked(tokens)
    _save(locks)
    return {"bundle_id": bundle_id, "bot": bot, "token": token, "token_id": rec["id"],
            "revoked_token_ids": revoked, "previous_bot": previous.get("bot", "")}


def _known_apps() -> list:
    cfg = config_mod.load()
    names = [a["bundle_id"] for a in config_mod.apps(cfg)]
    for b in load()["apps"]:
        if b not in names:
            names.append(b)
    return names


def create_project(bot_identity: dict, bundle_id: str, name: str = "") -> dict:
    """A bot creates a new project. The name and identifier are validated against the registered
    applications and the active assignments to avoid duplicates."""
    if not bot_identity or not bot_identity.get("valid"):
        record_rejection((bot_identity or {}).get("bot", ""), bundle_id, "create_project", "bad_token")
        raise AssignmentRejected("bad_token", bundle_id)
    bundle_id = validate_bundle(bundle_id)
    bot = bot_identity["bot"]
    if "apps" not in bot_identity["permissions"] and "configure" not in bot_identity["permissions"]:
        record_rejection(bot, bundle_id, "create_project", "no_permission")
        raise AssignmentRejected("no_permission", bundle_id, "apps")
    with filelock.locked(locks_path()):
        wanted = str(name or "").strip().lower()
        for a in config_mod.apps(config_mod.load()):
            if a["bundle_id"].lower() == bundle_id.lower() or (wanted and str(a.get("name") or "").strip().lower() == wanted):
                raise AssignmentError("The application %s already exists. A bot can create only a new application." % bundle_id)
        if bundle_id in load()["apps"]:
            raise AssignmentError("The project %s already exists." % bundle_id)

        def change(cfg):
            kept = config_mod.apps(cfg)
            kept.append({"bundle_id": bundle_id, "app_id": "", "name": str(name or "").strip(),
                         "canary_group": "", "fleet_group": "", "platform": ""})
            cfg["apps"] = sorted(kept, key=lambda a: a["bundle_id"])

        config_mod.update(change)
        result = _assign_locked(bundle_id, bot, "bot " + bot)
    result["project_api"] = _start_project_api(bundle_id)
    return result


def take(bot_identity: dict, bundle_id: str) -> dict:
    """A bot takes a free application that no bot held before. A released application needs the
    owner to assign it."""
    if not bot_identity or not bot_identity.get("valid"):
        record_rejection("", bundle_id, "take", "bad_token")
        raise AssignmentRejected("bad_token", bundle_id)
    bundle_id = validate_bundle(bundle_id)
    bot = bot_identity["bot"]
    if not bot_tokens.allows_app({"apps": bot_identity["apps"]}, bundle_id):
        record_rejection(bot, bundle_id, "take", "app_not_allowed")
        raise AssignmentRejected("app_not_allowed", bundle_id)
    with filelock.locked(locks_path()):
        e = _entry(load(), bundle_id)
        if e is not None:
            record_rejection(bot, bundle_id, "take", "not_assigned")
            if e.get("state") == "held":
                raise AssignmentError("The application %s is already in development. A bot can create only a new one." % bundle_id)
            raise AssignmentError("The application %s was released. Only the owner can assign it again." % bundle_id)
        result = _assign_locked(bundle_id, bot, "bot " + bot)
    result["project_api"] = _start_project_api(bundle_id)
    return result


def owner_assign(bundle_id: str, bot: str, permissions=None) -> dict:
    """The owner assigns or reassigns an application to a bot. Issues a new project token."""
    bundle_id = validate_bundle(bundle_id)
    bot = str(bot or "").strip()
    if not bot:
        raise AssignmentError("Name the bot.")
    with filelock.locked(locks_path()):
        result = _assign_locked(bundle_id, bot, "owner", permissions)
    _stop_project_api(bundle_id)
    result["project_api"] = _start_project_api(bundle_id)
    return result


def release(bundle_id: str, bot_identity=None, saved_state=None) -> dict:
    """Release an application. The assigned bot can release its own application, and the owner
    can release any. Project tokens of the application are revoked and its sub API stops."""
    bundle_id = validate_bundle(bundle_id)
    with filelock.locked(locks_path()):
        locks = load()
        e = _entry(locks, bundle_id)
        if e is None or e.get("state") != "held":
            raise AssignmentError("The application %s is not assigned to any bot." % bundle_id)
        if bot_identity is not None:
            if not bot_identity.get("valid") or bot_identity.get("bot") != e.get("bot"):
                record_rejection(bot_identity.get("bot", ""), bundle_id, "release_assignment", "not_assigned")
                raise AssignmentRejected("not_assigned", bundle_id)
        tokens = bot_tokens.load()
        revoked = bot_tokens.revoke_project_tokens_locked(tokens, bundle_id, "application released")
        e["state"] = "released"
        e["released_at"] = now()
        e["token_id"] = ""
        if isinstance(saved_state, dict):
            e["saved_state"] = saved_state
        hist = list(e.get("history") or [])
        hist.append({"at": now(), "event": "released", "bot": e.get("bot", ""), "by": "owner" if bot_identity is None else "bot"})
        e["history"] = hist[-50:]
        bot_tokens.save_locked(tokens)
        _save(locks)
    stopped = _stop_project_api(bundle_id)
    return {"bundle_id": bundle_id, "state": "released", "revoked_token_ids": revoked, "project_api": stopped}


def list_assignments() -> list:
    out = []
    for b, e in sorted(load()["apps"].items()):
        if isinstance(e, dict):
            out.append({"bundle_id": b, "bot": e.get("bot", ""), "state": e.get("state", ""),
                        "taken_at": e.get("taken_at", ""), "released_at": e.get("released_at", ""),
                        "token_id": e.get("token_id", "")})
    return out


def _check(ident: dict, bundle_id: str, permission: str, operation: str) -> None:
    bot = ident.get("bot", "")
    if not ident.get("valid"):
        record_rejection(bot, bundle_id, operation, "bad_token")
        raise AssignmentRejected("bad_token", bundle_id)
    # The token must still be active now, not only when the identity was built.
    tokens = bot_tokens.load()
    live = [t for t in tokens["tokens"] if t.get("id") == ident.get("token_id") and t.get("state") == "active"]
    if not live:
        record_rejection(bot, bundle_id, operation, "bad_token")
        raise AssignmentRejected("bad_token", bundle_id)
    if permission and permission not in (live[0].get("permissions") or []):
        record_rejection(bot, bundle_id, operation, "no_permission")
        raise AssignmentRejected("no_permission", bundle_id, permission)
    if not bot_tokens.allows_app(live[0], bundle_id):
        record_rejection(bot, bundle_id, operation, "app_not_allowed")
        raise AssignmentRejected("app_not_allowed", bundle_id)
    e = _entry(load(), bundle_id)
    if e is None or e.get("state") != "held" or e.get("bot") != bot:
        record_rejection(bot, bundle_id, operation, "not_assigned")
        raise AssignmentRejected("not_assigned", bundle_id)
    if live[0].get("kind") == "project" and live[0].get("project") != bundle_id:
        record_rejection(bot, bundle_id, operation, "not_assigned")
        raise AssignmentRejected("not_assigned", bundle_id)


@contextlib.contextmanager
def guard(bundle_id: str, permission: str = "", operation: str = "", ident=None):
    """Hold the assignment lock while checking and running one operation on an application.

    The owner (no bot identity) passes without checks. A bot passes only when its token is
    valid, has the permission, is allowed on the application, and the bot holds the application.
    """
    ident = current_identity() if ident is None else ident
    if ident is None or not bundle_id:
        yield
        return
    with filelock.locked(locks_path()):
        _check(ident, str(bundle_id), permission, operation or permission)
        yield


def check_read_all_for(ident: dict) -> list:
    if not ident or not ident.get("valid"):
        return []
    return [a["bundle_id"] for a in list_assignments() if a["state"] == "held" and a["bot"] == ident.get("bot")]


def check_read_all(operation: str = "status") -> list | None:
    """For listings without one application. Returns None for the owner (show everything), or
    the list of applications the bot holds."""
    ident = current_identity()
    if ident is None:
        return None
    if not ident.get("valid"):
        record_rejection("", "", operation, "bad_token")
        raise AssignmentRejected("bad_token", "")
    return [a["bundle_id"] for a in list_assignments() if a["state"] == "held" and a["bot"] == ident.get("bot")]
