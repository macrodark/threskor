"""Owner only local store for customer storage provider secrets.

Secrets are kept in ~/.threskor/secrets.json with permissions 0600, separate from config.json.
They are never printed to standard output, never written to logs and never sent to the visual
monitor. The monitor and CLI receive only boolean presence flags.
"""

import json
import os

from . import config as config_mod
from . import filelock
from .errors import StorageError

SECRETS_SCHEMA = 1


def secrets_path() -> str:
    return os.path.join(config_mod.home_dir(), "secrets.json")


def _load_raw() -> dict:
    path = secrets_path()
    if not os.path.exists(path):
        return {"schema": SECRETS_SCHEMA, "apps": {}}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise StorageError("The local secrets file could not be read: %s" % exc.__class__.__name__)
    if not isinstance(data, dict) or not isinstance(data.get("apps"), dict):
        return {"schema": SECRETS_SCHEMA, "apps": {}}
    return data


def _save_raw(data: dict) -> None:
    config_mod.ensure_home()
    path = secrets_path()
    data["schema"] = SECRETS_SCHEMA
    filelock.write_json_atomic(path, data)
    os.chmod(path, 0o600)


def set_secrets(bundle_id: str, provider: str, values: dict) -> None:
    bundle = (bundle_id or "").strip()
    prov = (provider or "").strip().lower()
    if not bundle or not prov:
        raise StorageError("Bundle id and provider are required to store secrets.")
    cleaned = {}
    for k, v in (values or {}).items():
        if v is not None and str(v).strip() != "":
            cleaned[str(k).strip()] = str(v).strip()
    if not cleaned:
        return
    config_mod.ensure_home()
    path = secrets_path()
    with filelock.locked(path):
        data = _load_raw()
        app_map = data.setdefault("apps", {}).setdefault(bundle, {})
        prov_map = app_map.setdefault(prov, {})
        prov_map.update(cleaned)
        _save_raw(data)


def get_secrets(bundle_id: str, provider: str) -> dict:
    bundle = (bundle_id or "").strip()
    prov = (provider or "").strip().lower()
    if not bundle or not prov:
        return {}
    path = secrets_path()
    if not os.path.exists(path):
        return {}
    with filelock.locked(path):
        data = _load_raw()
        found = data.get("apps", {}).get(bundle, {}).get(prov, {})
        return dict(found) if isinstance(found, dict) else {}


def secret_presence(bundle_id: str, provider: str, keys: tuple) -> dict:
    """Return only boolean presence flags for each secret key. Never return values."""
    stored = get_secrets(bundle_id, provider)
    return {k: bool(stored.get(k)) for k in keys}


def clear_secrets(bundle_id: str, provider: str | None = None) -> None:
    bundle = (bundle_id or "").strip()
    path = secrets_path()
    if not bundle or not os.path.exists(path):
        return
    with filelock.locked(path):
        data = _load_raw()
        apps_map = data.get("apps", {})
        if bundle not in apps_map:
            return
        if provider:
            apps_map[bundle].pop(provider.strip().lower(), None)
            if not apps_map[bundle]:
                apps_map.pop(bundle, None)
        else:
            apps_map.pop(bundle, None)
        _save_raw(data)


def redact(text: str, secrets_map: dict | None) -> str:
    """Scrub any known secret value from an error string before reporting or logging."""
    out = str(text or "")
    for val in (secrets_map or {}).values():
        s = str(val or "")
        if len(s) >= 4 and s in out:
            out = out.replace(s, "[REDACTED]")
    return out
