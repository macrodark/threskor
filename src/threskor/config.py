"""Local configuration. Everything lives in one folder on the user's own computer."""

import copy
import json
import os

from . import filelock
from .errors import ConfigError

DEFAULTS = {
    "key_path": "",
    "key_id": "",
    "issuer_id": "",
    "app_id": "",
    "platform": "IOS",
    "canary_group": "Canary",
    "fleet_group": "Fleet",
    "offering_mode": "own_use",
    "commercial_license_path": "",
    "processing_timeout_minutes": 60,
    "poll_seconds": 30,
    "apps": [],
    "inbox_workers": 4,
    "language": "en",
    "real_upload_authorized": True,
    "real_upload_authorized_by": "owner",
    "real_upload_authorized_at": "2026-12-23T21:57:00Z",
    "api_port": 8770,
}

XCODE_FIELDS = ("project", "scheme", "configuration", "destination", "export_options",
                "export_method", "team_id", "output")

APP_FIELDS = ("bundle_id", "app_id", "name", "canary_group", "fleet_group", "platform")
MAX_INBOX_WORKERS = 64

PLATFORMS = ("IOS", "MAC_OS", "TV_OS", "VISION_OS")


def home_dir() -> str:
    override = os.environ.get("THRESKOR_HOME")
    if override:
        return os.path.abspath(os.path.expanduser(override))
    return os.path.join(os.path.expanduser("~"), ".threskor")


def config_path() -> str:
    return os.path.join(home_dir(), "config.json")


def registry_path() -> str:
    return os.path.join(home_dir(), "registry.json")


def license_log_path() -> str:
    return os.path.join(home_dir(), "license_events.log")


def ensure_home() -> str:
    path = home_dir()
    os.makedirs(path, mode=0o700, exist_ok=True)
    return path


def load() -> dict:
    cfg = copy.deepcopy(DEFAULTS)
    path = config_path()
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                stored = json.load(fh)
        except (OSError, ValueError) as exc:
            raise ConfigError("The configuration file cannot be read: %s" % exc.__class__.__name__)
        if not isinstance(stored, dict):
            raise ConfigError("The configuration file must contain a JSON object.")
        for key, value in stored.items():
            if key in DEFAULTS:
                cfg[key] = value
        try:
            cfg["schema"] = int(stored.get("schema", 1))
        except (TypeError, ValueError):
            cfg["schema"] = 1
    return cfg


def _clean(cfg: dict) -> dict:
    clean = {k: cfg.get(k, copy.deepcopy(DEFAULTS[k])) for k in DEFAULTS}
    # Keep the schema version written by the migrations, and never lower a newer one.
    try:
        schema = int(cfg.get("schema", 0) or 0)
    except (TypeError, ValueError):
        schema = 0
    if schema:
        clean["schema"] = schema
    return clean


def save(cfg: dict) -> str:
    ensure_home()
    path = config_path()
    clean = _clean(cfg)
    with filelock.locked(path):
        filelock.write_json_atomic(path, clean)
    return path


def update(change) -> dict:
    """Load, change and save the configuration as one locked step, so simultaneous bots
    that add different applications do not lose each other's changes."""
    ensure_home()
    with filelock.locked(config_path()):
        cfg = load()
        change(cfg)
        path = config_path()
        clean = _clean(cfg)
        filelock.write_json_atomic(path, clean)
        return clean


def validate_platform(value: str) -> str:
    v = (value or "").strip().upper()
    if v not in PLATFORMS:
        raise ConfigError("Platform must be one of: %s" % ", ".join(PLATFORMS))
    return v


def validate_workers(value) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise ConfigError("The number of inbox workers must be a whole number.")
    if n < 1 or n > MAX_INBOX_WORKERS:
        raise ConfigError("The number of inbox workers must be between 1 and %d." % MAX_INBOX_WORKERS)
    return n


def _clean_storage(raw) -> dict:
    if not isinstance(raw, dict):
        return {"mode": "mac", "provider": "", "fields": {}}
    mode = str(raw.get("mode") or "mac").strip().lower()
    if mode not in ("mac", "server", "dual"):
        mode = "mac"
    provider = str(raw.get("provider") or "").strip().lower()
    fields = raw.get("fields")
    clean_fields = {}
    if isinstance(fields, dict):
        for k, v in fields.items():
            if v is not None:
                clean_fields[str(k).strip()] = str(v).strip()
    return {"mode": mode, "provider": provider, "fields": clean_fields}


def apps(cfg: dict) -> list:
    """Return the configured list of applications, cleaned. A bad entry is skipped, not fatal."""
    raw = cfg.get("apps")
    if not isinstance(raw, list):
        return []
    out = []
    seen = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        bundle = str(item.get("bundle_id") or "").strip()
        if not bundle or bundle in seen:
            continue
        seen.add(bundle)
        entry = {k: item.get(k, "") for k in APP_FIELDS}
        entry["bundle_id"] = bundle
        for k in APP_FIELDS:
            entry[k] = "" if entry[k] is None else str(entry[k]).strip()
        if "storage" in item and isinstance(item.get("storage"), dict):
            entry["storage"] = _clean_storage(item.get("storage"))
        if isinstance(item.get("xcode"), dict):
            entry["xcode"] = {k: "" if item["xcode"].get(k) is None else str(item["xcode"].get(k)).strip()
                             for k in XCODE_FIELDS}
        out.append(entry)
    return out


def find_app(cfg: dict, bundle_id: str) -> dict | None:
    for a in apps(cfg):
        if a["bundle_id"] == bundle_id:
            return a
    return None
