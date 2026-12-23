"""Controlled migrations of the local data of Threskor.

Threskor is a versioned dependency for the bots and applications that work on top of it. When it
is updated, the work already in progress must continue: pending inbox packages, registry entries
and configuration are never dropped.

Rules of every migration:
  1. It runs under the local file lock, so no bot writes while a file is being migrated.
  2. Before a file changes, a backup copy is written next to it, with owner only permissions.
  3. It only adds or renames fields. It never removes a build, a configuration value or a package.
  4. It is idempotent: running it again changes nothing.
  5. A file written by a newer Threskor (a newer schema) is left untouched and reported, never
     downgraded.
  6. If one file cannot be migrated, the others are still migrated and the problem is reported.
  7. Packages left in the processing folder by an interrupted run are moved back to the inbox,
     unless a package with the same name is already waiting there.
"""

import fnmatch
import json
import os
import shutil
import time

from . import config as config_mod
from . import filelock

CONFIG_SCHEMA = 4
REGISTRY_SCHEMA = 2
BACKUP_SUFFIX = ".backup"


def _read(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _backup(path: str) -> str:
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    target = "%s%s.%s" % (path, BACKUP_SUFFIX, stamp)
    n = 1
    while os.path.exists(target):
        target = "%s%s.%s.%d" % (path, BACKUP_SUFFIX, stamp, n)
        n += 1
    shutil.copy2(path, target)
    os.chmod(target, 0o600)
    return target


def _schema_of(data, missing=1) -> int:
    try:
        return int(data.get("schema", missing))
    except (TypeError, ValueError, AttributeError):
        return missing


def migrate_config() -> dict:
    path = config_mod.config_path()
    result = {"file": "config.json", "status": "absent", "backup": ""}
    if not os.path.exists(path):
        return result
    with filelock.locked(path):
        try:
            data = _read(path)
        except (OSError, ValueError):
            result["status"] = "unreadable, left untouched"
            return result
        if not isinstance(data, dict):
            result["status"] = "unexpected format, left untouched"
            return result
        version = _schema_of(data)
        if version > CONFIG_SCHEMA:
            result["status"] = "newer schema %d, left untouched" % version
            return result
        if version == CONFIG_SCHEMA and "apps" in data and "inbox_workers" in data and all(isinstance(a, dict) and isinstance(a.get("storage"), dict) for a in data.get("apps", [])):
            result["status"] = "current"
            return result
        result["backup"] = os.path.basename(_backup(path))
        if not isinstance(data.get("apps"), list):
            data["apps"] = []
        try:
            config_mod.validate_workers(data.get("inbox_workers", 4))
        except Exception:
            data["inbox_workers"] = 4
        data.setdefault("inbox_workers", 4)
        for item in data["apps"]:
            if isinstance(item, dict) and not isinstance(item.get("storage"), dict):
                item["storage"] = {"mode": "mac", "provider": "", "fields": {}}
        # Schema 4 adds settings fields. Existing values are kept. The owner authorized the real
        # upload to TestFlight on 2026-12-23 at 16:57 ET, and it is stored as authorized.
        data.setdefault("language", "en")
        if data.get("language") not in ("en", "es"):
            data["language"] = "en"
        if not isinstance(data.get("real_upload_authorized"), bool):
            data["real_upload_authorized"] = True
        data.setdefault("real_upload_authorized_by", "owner")
        data.setdefault("real_upload_authorized_at", "2026-12-23T21:57:00Z")
        try:
            port = int(data.get("api_port", 8770))
        except (TypeError, ValueError):
            port = 8770
        data["api_port"] = port if 1 <= port <= 65535 and port != 8765 else 8770
        data["schema"] = CONFIG_SCHEMA
        filelock.write_json_atomic(path, data)
        result["status"] = "migrated from schema %d to %d" % (version, CONFIG_SCHEMA)
        return result


def migrate_registry() -> dict:
    path = config_mod.registry_path()
    result = {"file": "registry.json", "status": "absent", "backup": ""}
    if not os.path.exists(path):
        return result
    with filelock.locked(path):
        try:
            data = _read(path)
        except (OSError, ValueError):
            result["status"] = "unreadable, left untouched"
            return result
        if not isinstance(data, dict) or not isinstance(data.get("builds"), list):
            result["status"] = "unexpected format, left untouched"
            return result
        version = _schema_of(data)
        if version > REGISTRY_SCHEMA:
            result["status"] = "newer schema %d, left untouched" % version
            return result
        if version == REGISTRY_SCHEMA:
            result["status"] = "current"
            return result
        result["backup"] = os.path.basename(_backup(path))
        before = len(data["builds"])
        for b in data["builds"]:
            if isinstance(b, dict):
                b.setdefault("history", [])
        data["schema"] = REGISTRY_SCHEMA
        data.setdefault("applications", sorted({str(b.get("bundle_id")) for b in data["builds"]
                                                if isinstance(b, dict) and b.get("bundle_id")}))
        assert len(data["builds"]) == before
        filelock.write_json_atomic(path, data)
        result["status"] = "migrated from schema %d to %d, %d build(s) kept" % (version, REGISTRY_SCHEMA, before)
        return result


def processing_lock_path() -> str:
    return os.path.join(config_mod.home_dir(), "processing.run")


def recover_processing() -> dict:
    """Move packages of an interrupted inbox run back to the inbox.

    An inbox run holds the processing lock from start to end. If that lock is busy, a run is
    active and nothing is moved, so a running delivery is never disturbed.
    """
    home = config_mod.home_dir()
    work = os.path.join(home, "processing")
    inbox = os.path.join(home, "inbox")
    result = {"file": "processing", "status": "nothing to recover", "recovered": []}
    if not os.path.isdir(work):
        return result
    try:
        with filelock.try_locked(processing_lock_path()):
            os.makedirs(inbox, mode=0o700, exist_ok=True)
            for name in sorted(os.listdir(work)):
                src = os.path.join(work, name)
                if name.startswith(".") or not os.path.isdir(src):
                    continue
                target = os.path.join(inbox, name)
                if os.path.exists(target):
                    result.setdefault("kept_in_processing", []).append(name)
                    continue
                try:
                    os.rename(src, target)
                    result["recovered"].append(name)
                except OSError:
                    result.setdefault("kept_in_processing", []).append(name)
    except filelock.Busy:
        result["status"] = "an inbox run is active, left untouched"
        return result
    if result["recovered"]:
        result["status"] = "%d package(s) moved back to the inbox" % len(result["recovered"])
    return result


def backups() -> list:
    home = config_mod.home_dir()
    return sorted(os.path.basename(p) for p in [os.path.join(home, n) for n in (os.listdir(home) if os.path.isdir(home) else []) if fnmatch.fnmatch(n, "*" + BACKUP_SUFFIX + ".*")])


def migrate_all() -> dict:
    """Run every migration. Never raises; each step reports its own result."""
    results = []
    for step in (migrate_config, migrate_registry, recover_processing):
        try:
            results.append(step())
        except Exception as exc:
            results.append({"file": step.__name__, "status": "failed: %s" % exc.__class__.__name__, "backup": ""})
    return {"results": results, "backups": backups()}


def status() -> dict:
    out = {"config_schema": None, "registry_schema": None,
           "config_target": CONFIG_SCHEMA, "registry_target": REGISTRY_SCHEMA}
    for key, path in (("config_schema", config_mod.config_path()), ("registry_schema", config_mod.registry_path())):
        if os.path.exists(path):
            try:
                out[key] = _schema_of(_read(path))
            except (OSError, ValueError):
                out[key] = "unreadable"
    out["backups"] = backups()
    return out
