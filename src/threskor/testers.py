"""TestFlight beta tester and group administration module.

Works against either MockAppleClient (local test mode) or AppleClient (App Store Connect API).
All operations validate inputs locally and isolate errors per call.
"""

import json
import os
import re

from . import config as config_mod
from .errors import ConfigError

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def validate_email(email: str) -> str:
    clean = (email or "").strip().lower()
    if not clean or not EMAIL_RE.match(clean):
        raise ConfigError("Enter a valid tester email address.")
    return clean


def resolve_app_id(client, cfg: dict, bundle_id: str | None = None) -> str:
    bid = (bundle_id or "").strip()
    if bid:
        listed = config_mod.find_app(cfg, bid)
        if listed and listed.get("app_id"):
            return listed["app_id"]
        return client.find_app(bid)["id"]
    if cfg.get("app_id"):
        return cfg["app_id"]
    apps_list = config_mod.apps(cfg)
    if len(apps_list) == 1:
        only = apps_list[0]
        return only["app_id"] or client.find_app(only["bundle_id"])["id"]
    if len(apps_list) > 1:
        raise ConfigError("Several applications are configured. Name one with: --bundle-id <bundle id>")
    raise ConfigError("Specify an application with --bundle-id or configure a default app id.")


def list_groups(client, cfg: dict, bundle_id: str | None = None) -> list:
    app_id = resolve_app_id(client, cfg, bundle_id)
    return client.list_groups(app_id)


def list_testers(client, cfg: dict, bundle_id: str | None = None, group_name: str = "") -> list:
    app_id = resolve_app_id(client, cfg, bundle_id)
    group_id = None
    if group_name:
        group_id = client.group_by_name(app_id, group_name)["id"]
    return client.list_testers(app_id, group_id=group_id)


def add_tester(
    client,
    cfg: dict,
    email: str,
    first_name: str = "",
    last_name: str = "",
    bundle_id: str | None = None,
    group_name: str = "",
) -> dict:
    clean_email = validate_email(email)
    group_id = None
    if group_name:
        app_id = resolve_app_id(client, cfg, bundle_id)
        group_id = client.group_by_name(app_id, group_name)["id"]
    return client.add_tester(clean_email, first_name=first_name, last_name=last_name, group_id=group_id)


def assign_tester(client, cfg: dict, email: str, group_name: str, bundle_id: str | None = None) -> dict:
    clean_email = validate_email(email)
    if not (group_name or "").strip():
        raise ConfigError("A TestFlight group name is required.")
    app_id = resolve_app_id(client, cfg, bundle_id)
    group = client.group_by_name(app_id, group_name.strip())
    return client.assign_tester_to_group(clean_email, group["id"])


def remove_tester(client, cfg: dict, email: str, bundle_id: str | None = None, group_name: str = "") -> dict:
    clean_email = validate_email(email)
    group_id = None
    if group_name:
        app_id = resolve_app_id(client, cfg, bundle_id)
        group_id = client.group_by_name(app_id, group_name.strip())["id"]
    return client.remove_tester(clean_email, group_id=group_id)


def local_mock_summary(bundle_id: str | None = None) -> dict:
    """Read local simulated TestFlight groups and testers for the visual monitor without network."""
    path = os.path.join(config_mod.home_dir(), "mock_apple.json")
    if not os.path.exists(path):
        return {"groups": [], "testers_count": 0}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {"groups": [], "testers_count": 0}
    apps_map = data.get("apps", {}) if isinstance(data, dict) else {}
    target_app_id = apps_map.get(bundle_id, {}).get("id") if bundle_id and isinstance(apps_map, dict) else None
    groups_out = []
    testers_map = data.get("testers", {}) if isinstance(data.get("testers"), dict) else {}
    for gid, g in (data.get("groups", {}) or {}).items():
        if not isinstance(g, dict):
            continue
        if target_app_id and g.get("app") != target_app_id:
            continue
        members = [t for t in testers_map.values() if isinstance(t, dict) and gid in (t.get("groups") or [])]
        groups_out.append({
            "id": gid,
            "name": str(g.get("name", "")),
            "internal": bool(g.get("internal", False)),
            "testers": len(members),
        })
    if target_app_id:
        group_ids = {g["id"] for g in groups_out}
        count = sum(
            1 for t in testers_map.values()
            if isinstance(t, dict) and any(gid in group_ids for gid in (t.get("groups") or []))
        )
    else:
        count = len(testers_map)
    return {"groups": groups_out, "testers_count": count}
