"""Functionality field of each project: documentation readable by the bot assigned to it.

One JSON file per project in ~/.threskor/projects/<bundle id>/functionality.json, owner only
permissions (0600). It has a structured part (purpose, modules, flows, capabilities, actions
allowed to the bot, restrictions) and a plain text part inside the same file, so there is one
source of truth. It never stores App Store Connect keys or other secrets.
"""

import json
import os
import re

from . import config as config_mod
from . import filelock
from .errors import ConfigError

FORMAT_VERSION = "1"
STRUCTURED_KEYS = ("purpose", "modules", "flows", "capabilities", "allowed_actions", "restrictions")
SECRET_HINTS = re.compile(r"(private key|BEGIN [A-Z ]*PRIVATE|issuer_id\s*[:=]|secret_access_key\s*[:=]|api[_ ]?key\s*[:=])", re.I)


def projects_dir() -> str:
    return os.path.join(config_mod.home_dir(), "projects")


def safe_name(bundle_id: str) -> str:
    b = str(bundle_id or "").strip()
    if not b or not re.match(r"^[A-Za-z0-9][A-Za-z0-9.\-]{0,154}$", b) or ".." in b:
        raise ConfigError("The application identifier is not valid.")
    return b


def project_dir(bundle_id: str) -> str:
    return os.path.join(projects_dir(), safe_name(bundle_id))


def functionality_path(bundle_id: str) -> str:
    return os.path.join(project_dir(bundle_id), "functionality.json")


def default_document(bundle_id: str, name: str = "") -> dict:
    return {
        "format_version": FORMAT_VERSION,
        "bundle_id": bundle_id,
        "name": name or bundle_id,
        "structured": {"purpose": "", "modules": [], "flows": [], "capabilities": [],
                       "allowed_actions": [], "restrictions": []},
        "text": "",
    }


def _contains_secret(value) -> bool:
    if isinstance(value, str):
        return bool(SECRET_HINTS.search(value))
    if isinstance(value, dict):
        return any(_contains_secret(k) or _contains_secret(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_contains_secret(v) for v in value)
    return False


def normalize(bundle_id: str, doc) -> dict:
    if not isinstance(doc, dict):
        raise ConfigError("The functionality field must be a JSON object.")
    out = default_document(bundle_id, str(doc.get("name") or ""))
    structured = doc.get("structured") if isinstance(doc.get("structured"), dict) else {}
    for key in STRUCTURED_KEYS:
        value = structured.get(key, doc.get(key))
        if key == "purpose":
            out["structured"][key] = "" if value is None else str(value)
        elif value is None:
            out["structured"][key] = []
        elif isinstance(value, list):
            out["structured"][key] = value
        else:
            out["structured"][key] = [value]
    text = doc.get("text", "")
    out["text"] = "" if text is None else str(text)
    if _contains_secret(out):
        raise ConfigError("The functionality field must not contain keys or secrets.")
    return out


def read(bundle_id: str) -> dict:
    path = functionality_path(bundle_id)
    if not os.path.exists(path):
        return default_document(bundle_id)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        raise ConfigError("The functionality field of %s cannot be read." % bundle_id)
    return normalize(bundle_id, data)


def write(bundle_id: str, doc) -> dict:
    clean = normalize(bundle_id, doc)
    folder = project_dir(bundle_id)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    path = functionality_path(bundle_id)
    with filelock.locked(path):
        filelock.write_json_atomic(path, clean, mode=0o600)
    return clean
