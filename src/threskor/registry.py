"""Local fleet registry. A JSON file on this computer records every build and every step.

It stores only build facts: app bundle id, version, build number, checksum, state and times.
It stores no personal data and never leaves this computer.
"""

import datetime
import json
import os

from . import config as config_mod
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
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def add(entry: dict) -> dict:
    data = load()
    entry = dict(entry)
    entry.setdefault("history", [])
    entry["history"].append({"at": now(), "state": entry.get("state", "verified")})
    data["builds"].append(entry)
    save(data)
    return entry


def find(bundle_id: str, build: str) -> dict | None:
    for b in load()["builds"]:
        if b.get("bundle_id") == bundle_id and str(b.get("build")) == str(build):
            return b
    return None


def update(bundle_id: str, build: str, state: str | None = None, note: str = "", **fields) -> dict:
    if state is not None and state not in STATES:
        raise StateError("Unknown state: %s" % state)
    data = load()
    for b in data["builds"]:
        if b.get("bundle_id") == bundle_id and str(b.get("build")) == str(build):
            b.update(fields)
            if state is not None:
                b["state"] = state
                b.setdefault("history", []).append({"at": now(), "state": state, "note": note} if note else {"at": now(), "state": state})
            save(data)
            return b
    raise StateError("Build %s of %s is not in the fleet registry." % (build, bundle_id))


def builds_for(bundle_id: str) -> list:
    return [b for b in load()["builds"] if b.get("bundle_id") == bundle_id]


def last_stable_before(bundle_id: str, build: str) -> dict | None:
    candidates = [
        b for b in builds_for(bundle_id)
        if str(b.get("build")) != str(build) and b.get("state") in ("fleet",)
    ]
    return candidates[-1] if candidates else None
