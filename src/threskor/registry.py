"""Local fleet registry. A JSON file on this computer records every build and every step.

It stores only build facts: app bundle id, version, build number, checksum, state and times.
It stores no personal data and never leaves this computer.

Every change is a read, modify and write cycle held under a local file lock, so several bots
working at the same time on several applications never lose or corrupt records.
"""

import datetime
import json
import os

from . import config as config_mod
from . import filelock
from .errors import StateError

STATES = (
    "verified",
    "uploaded",
    "processing",
    "processed",
    "canary",
    "canary_passed",
    "canary_failed",
    "fleet",
    "rolled_back",
    "expired",
    "failed",
)


def now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load() -> dict:
    path = config_mod.registry_path()
    if not os.path.exists(path):
        return {"schema": 1, "builds": []}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        raise StateError("The fleet registry cannot be read.")
    if not isinstance(data, dict) or not isinstance(data.get("builds"), list):
        raise StateError("The fleet registry has an unexpected format.")
    return data


def save(data: dict) -> None:
    config_mod.ensure_home()
    path = config_mod.registry_path()
    with filelock.locked(path):
        filelock.write_json_atomic(path, data)


def _modify(change):
    config_mod.ensure_home()
    with filelock.locked(config_mod.registry_path()):
        data = load()
        result = change(data)
        filelock.write_json_atomic(config_mod.registry_path(), data)
        return result


def _same(b: dict, bundle_id: str, build: str) -> bool:
    return b.get("bundle_id") == bundle_id and str(b.get("build")) == str(build)


def add(entry: dict) -> dict:
    entry = dict(entry)
    entry.setdefault("history", [])
    entry["history"].append({"at": now(), "state": entry.get("state", "verified")})

    def change(data):
        data["builds"].append(entry)

    _modify(change)
    return entry


def claim(entry: dict, allowed_states=("failed",)) -> dict:
    """Add a new build, or restart one that is in an allowed state, as one locked step.

    If the build is already recorded in another state, raise StateError. Because the check and
    the write happen under the same lock, two bots cannot both start the same build.
    """
    entry = dict(entry)

    def change(data):
        for b in data["builds"]:
            if _same(b, entry["bundle_id"], entry["build"]):
                if b.get("state") not in allowed_states:
                    raise StateError(
                        "Build %s is already in the fleet registry with state %s." % (entry["build"], b.get("state"))
                    )
                for key in ("app_id", "ipa_sha256", "version", "mock", "provider", "source"):
                    if key in entry:
                        b[key] = entry[key]
                b["state"] = entry.get("state", "verified")
                b.setdefault("history", []).append({"at": now(), "state": b["state"], "note": "started again"})
                return dict(b)
        new = dict(entry)
        new.setdefault("history", [])
        new["history"].append({"at": now(), "state": new.get("state", "verified")})
        data["builds"].append(new)
        return dict(new)

    return _modify(change)


def find(bundle_id: str, build: str) -> dict | None:
    for b in load()["builds"]:
        if _same(b, bundle_id, build):
            return b
    return None


def update(bundle_id: str, build: str, state: str | None = None, note: str = "", **fields) -> dict:
    if state is not None and state not in STATES:
        raise StateError("Unknown state: %s" % state)

    def change(data):
        for b in data["builds"]:
            if _same(b, bundle_id, build):
                b.update(fields)
                if state is not None:
                    b["state"] = state
                    b.setdefault("history", []).append(
                        {"at": now(), "state": state, "note": note} if note else {"at": now(), "state": state}
                    )
                return dict(b)
        raise StateError("Build %s of %s is not in the fleet registry." % (build, bundle_id))

    return _modify(change)


def builds_for(bundle_id: str) -> list:
    return [b for b in load()["builds"] if b.get("bundle_id") == bundle_id]


def last_stable_before(bundle_id: str, build: str) -> dict | None:
    candidates = [
        b for b in builds_for(bundle_id)
        if str(b.get("build")) != str(build) and b.get("state") in ("fleet",)
    ]
    return candidates[-1] if candidates else None
