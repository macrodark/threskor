"""Local configuration. Everything lives in one folder on the user's own computer."""

import json
import os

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
}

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
    cfg = dict(DEFAULTS)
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
    return cfg


def save(cfg: dict) -> str:
    ensure_home()
    path = config_path()
    clean = {k: cfg.get(k, DEFAULTS[k]) for k in DEFAULTS}
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(clean, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return path


def validate_platform(value: str) -> str:
    v = (value or "").strip().upper()
    if v not in PLATFORMS:
        raise ConfigError("Platform must be one of: %s" % ", ".join(PLATFORMS))
    return v
