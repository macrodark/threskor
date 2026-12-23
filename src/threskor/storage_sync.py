"""Per application storage orchestration, manual and automatic configuration, dual mode
replication with retry queue, and server mode package sync.

Every operation is isolated per application so a failure on one server or one application never
affects any other application or interrupts local work on the Mac.
"""

import json
import os
import shutil
import time

from . import config as config_mod
from . import filelock, storage_catalog, storage_providers, storage_secrets
from .errors import ConfigError, StorageError

QUEUE_SCHEMA = 1
STATUS_SCHEMA = 1


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def queue_path() -> str:
    return os.path.join(config_mod.home_dir(), "storage_queue.json")


def status_path() -> str:
    return os.path.join(config_mod.home_dir(), "storage_status.json")


def _load_json(path: str, default: dict) -> dict:
    if not os.path.exists(path):
        return dict(default)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else dict(default)
    except (OSError, ValueError):
        return dict(default)


def _save_json(path: str, data: dict) -> None:
    config_mod.ensure_home()
    filelock.write_json_atomic(path, data)
    os.chmod(path, 0o600)


def normalize_storage(raw) -> dict:
    """Return a clean storage configuration dictionary, defaulting safely to mac mode."""
    if not isinstance(raw, dict):
        return {"mode": "mac", "provider": "", "fields": {}}
    mode = str(raw.get("mode") or "mac").strip().lower()
    if mode not in storage_catalog.STORAGE_MODES:
        mode = "mac"
    provider = str(raw.get("provider") or "").strip().lower()
    if mode == "mac":
        return {"mode": "mac", "provider": provider if provider in storage_catalog.PROVIDERS else "", "fields": dict(raw.get("fields") or {}) if isinstance(raw.get("fields"), dict) else {}}
    if provider not in storage_catalog.PROVIDERS:
        provider = ""
    raw_fields = raw.get("fields") if isinstance(raw.get("fields"), dict) else {}
    allowed = set(storage_catalog.non_secret_keys_for(provider)) if provider else set()
    clean_fields = {}
    for k, v in raw_fields.items():
        if (not allowed or k in allowed) and v is not None:
            clean_fields[str(k)] = str(v).strip()
    return {"mode": mode, "provider": provider, "fields": clean_fields}


def storage_for(cfg: dict, bundle_id: str) -> dict:
    found = config_mod.find_app(cfg, bundle_id)
    if not found:
        return {"mode": "mac", "provider": "", "fields": {}}
    return normalize_storage(found.get("storage"))


def validate_mode(mode: str) -> str:
    m = (mode or "").strip().lower()
    if m not in storage_catalog.STORAGE_MODES:
        raise ConfigError("Storage mode must be one of: %s" % ", ".join(storage_catalog.STORAGE_MODES))
    return m


def validate_provider(provider: str) -> str:
    p = (provider or "").strip().lower()
    if p not in storage_catalog.PROVIDERS:
        raise ConfigError("Storage provider must be one of: %s" % ", ".join(storage_catalog.PROVIDERS))
    return p


def configure_app_storage(
    bundle_id: str,
    mode: str,
    provider: str = "",
    fields: dict | None = None,
    secrets: dict | None = None,
) -> dict:
    """Save mode, provider, non secret fields and secrets for one application."""
    bundle = (bundle_id or "").strip()
    if not bundle:
        raise ConfigError("Name the application with its bundle id.")
    clean_mode = validate_mode(mode)
    clean_provider = ""
    if clean_mode in ("server", "dual"):
        clean_provider = validate_provider(provider)
    elif provider:
        clean_provider = validate_provider(provider)

    allowed_non_secret = set(storage_catalog.non_secret_keys_for(clean_provider)) if clean_provider else set()
    allowed_secret = set(storage_catalog.secret_keys_for(clean_provider)) if clean_provider else set()

    clean_fields = {}
    for k, v in (fields or {}).items():
        key = str(k).strip()
        if key in allowed_secret:
            raise ConfigError("Field %s is a secret and must be passed as a secret, not a plain field." % key)
        if allowed_non_secret and key not in allowed_non_secret:
            raise ConfigError("Unknown field %s for provider %s." % (key, clean_provider))
        if v is not None:
            clean_fields[key] = str(v).strip()

    clean_secrets = {}
    for k, v in (secrets or {}).items():
        key = str(k).strip()
        if allowed_secret and key not in allowed_secret:
            raise ConfigError("Unknown secret field %s for provider %s." % (key, clean_provider))
        if v is not None and str(v).strip() != "":
            clean_secrets[key] = str(v).strip()

    if clean_provider and clean_secrets:
        storage_secrets.set_secrets(bundle, clean_provider, clean_secrets)

    saved = {}

    def change(cfg):
        listed = config_mod.apps(cfg)
        existing = None
        kept = []
        for a in listed:
            if a["bundle_id"] == bundle:
                existing = dict(a)
            else:
                kept.append(a)
        if existing is None:
            existing = {k: "" for k in config_mod.APP_FIELDS}
            existing["bundle_id"] = bundle
        prev_storage = normalize_storage(existing.get("storage"))
        merged_fields = dict(prev_storage.get("fields") or {}) if prev_storage.get("provider") == clean_provider else {}
        for k, v in clean_fields.items():
            if v == "":
                merged_fields.pop(k, None)
            else:
                merged_fields[k] = v
        existing["storage"] = {
            "mode": clean_mode,
            "provider": clean_provider,
            "fields": merged_fields,
        }
        kept.append(existing)
        cfg["apps"] = sorted(kept, key=lambda a: a["bundle_id"])
        saved["storage"] = existing["storage"]

    config_mod.update(change)
    return safe_app_storage(bundle)


def _record_status(bundle_id: str, state: str, note: str = "", last_key: str = "") -> None:
    path = status_path()
    config_mod.ensure_home()
    with filelock.locked(path):
        data = _load_json(path, {"schema": STATUS_SCHEMA, "apps": {}})
        entry = data.setdefault("apps", {}).setdefault(bundle_id, {})
        entry["state"] = state
        entry["updated_at"] = _now()
        if note is not None:
            entry["note"] = str(note)[:300]
        if last_key:
            entry["last_key"] = last_key
        data["schema"] = STATUS_SCHEMA
        _save_json(path, data)


def _enqueue(bundle_id: str, provider: str, package_dir: str, package_name: str, reason: str) -> dict:
    """Queue a failed dual mode replication so it can be retried later."""
    path = queue_path()
    config_mod.ensure_home()
    item = {
        "id": "%s:%s:%d" % (bundle_id, package_name, int(time.time())),
        "bundle_id": bundle_id,
        "provider": provider,
        "package_dir": os.path.abspath(package_dir),
        "package_name": package_name,
        "queued_at": _now(),
        "attempts": 1,
        "last_error": str(reason)[:300],
    }
    with filelock.locked(path):
        data = _load_json(path, {"schema": QUEUE_SCHEMA, "items": []})
        items = [
            i for i in data.get("items", [])
            if not (i.get("bundle_id") == bundle_id and i.get("package_name") == package_name)
        ]
        items.append(item)
        data["items"] = items
        data["schema"] = QUEUE_SCHEMA
        _save_json(path, data)
    return item


def pending_queue(bundle_id: str | None = None) -> list:
    path = queue_path()
    if not os.path.exists(path):
        return []
    with filelock.locked(path):
        data = _load_json(path, {"schema": QUEUE_SCHEMA, "items": []})
        items = data.get("items", []) if isinstance(data.get("items"), list) else []
        if bundle_id:
            return [i for i in items if i.get("bundle_id") == bundle_id]
        return list(items)


def _adapter_for_app(cfg: dict, bundle_id: str, allow_loopback: bool = False):
    st = storage_for(cfg, bundle_id)
    if not st["provider"]:
        raise StorageError("No storage provider is configured for %s." % bundle_id)
    secs = storage_secrets.get_secrets(bundle_id, st["provider"])
    return st, storage_providers.adapter_for(st["provider"], st["fields"], secs, allow_loopback=allow_loopback)


def autofill_app_storage(bundle_id: str, apply: bool = True, allow_loopback: bool = False) -> dict:
    """Query the provider API using the saved secret to fill non secret fields automatically."""
    cfg = config_mod.load()
    st, adapter = _adapter_for_app(cfg, bundle_id, allow_loopback=allow_loopback)
    res = adapter.autofill()
    discovered = res.get("discovered") or {}
    if apply and discovered:
        configure_app_storage(bundle_id, st["mode"], st["provider"], fields=discovered)
    return {
        "bundle_id": bundle_id,
        "provider": st["provider"],
        "applied": bool(apply and discovered),
        "discovered": discovered,
        "buckets": res.get("buckets") or [],
        "storage": safe_app_storage(bundle_id),
    }


def push_package_to_server(
    bundle_id: str,
    package_dir: str,
    package_name: str | None = None,
    folder: str = "packages",
    allow_loopback: bool = False,
) -> dict:
    """Upload one delivery package folder to the application's configured server."""
    cfg = config_mod.load()
    st, adapter = _adapter_for_app(cfg, bundle_id, allow_loopback=allow_loopback)
    name = package_name or os.path.basename(os.path.abspath(package_dir))
    key = storage_providers.upload_package(adapter, bundle_id, package_dir, name, folder=folder)
    _record_status(bundle_id, "synced", note="uploaded " + name, last_key=key)
    return {"bundle_id": bundle_id, "provider": st["provider"], "package": name, "key": key, "state": "synced"}


def replicate_after_delivery(
    bundle_id: str,
    package_dir: str,
    package_name: str,
    allow_loopback: bool = False,
) -> dict:
    """In dual mode, replicate a delivered package to the customer's server.

    Never raises to break local delivery: if the server fails, queues the copy for retry and
    returns a structured partial result.
    """
    cfg = config_mod.load()
    st = storage_for(cfg, bundle_id)
    if st["mode"] != "dual":
        return {"mode": st["mode"], "replicated": False, "queued": False, "error": ""}
    try:
        out = push_package_to_server(
            bundle_id, package_dir, package_name=package_name, folder="done", allow_loopback=allow_loopback
        )
        return {"mode": "dual", "replicated": True, "queued": False, "key": out["key"], "error": ""}
    except Exception as exc:
        reason = str(exc)
        _enqueue(bundle_id, st["provider"], package_dir, package_name, reason)
        _record_status(bundle_id, "retry_pending", note=reason)
        return {"mode": "dual", "replicated": False, "queued": True, "error": reason}


def retry_pending_copies(bundle_id: str | None = None, allow_loopback: bool = False) -> dict:
    """Retry queued dual mode copies. One failing app never stops the others."""
    path = queue_path()
    items = pending_queue(bundle_id)
    results = []
    errors = []
    completed_ids = set()
    cfg = config_mod.load()

    for item in items:
        b = item.get("bundle_id", "")
        pkg_dir = item.get("package_dir", "")
        pkg_name = item.get("package_name", "")
        try:
            if not os.path.isdir(pkg_dir):
                raise StorageError("Local package copy no longer exists at %s." % pkg_dir)
            st, adapter = _adapter_for_app(cfg, b, allow_loopback=allow_loopback)
            key = storage_providers.upload_package(adapter, b, pkg_dir, pkg_name, folder="done")
            _record_status(b, "synced", note="retry uploaded " + pkg_name, last_key=key)
            completed_ids.add(item.get("id"))
            results.append({"bundle_id": b, "package": pkg_name, "key": key, "status": "synced"})
        except Exception as exc:
            reason = str(exc)
            _record_status(b, "retry_pending", note=reason)
            errors.append({"bundle_id": b, "package": pkg_name, "code": "retry_failed", "message": reason, "recoverable": True})

    if items and os.path.exists(path):
        with filelock.locked(path):
            data = _load_json(path, {"schema": QUEUE_SCHEMA, "items": []})
            remaining = []
            err_by_pkg = {(e["bundle_id"], e["package"]): e["message"] for e in errors}
            for i in data.get("items", []):
                if i.get("id") in completed_ids:
                    continue
                k = (i.get("bundle_id"), i.get("package_name"))
                if k in err_by_pkg:
                    i = dict(i)
                    i["attempts"] = int(i.get("attempts", 1)) + 1
                    i["last_error"] = err_by_pkg[k][:300]
                remaining.append(i)
            data["items"] = remaining
            _save_json(path, data)

    return {"partial": bool(errors), "results": results, "errors": errors}


def pull_server_packages(bundle_id: str | None = None, inbox_dest: str | None = None, allow_loopback: bool = False) -> dict:
    """Pull waiting packages from configured servers for server mode applications into inbox."""
    cfg = config_mod.load()
    dest = inbox_dest or os.path.join(config_mod.home_dir(), "inbox")
    os.makedirs(dest, mode=0o700, exist_ok=True)
    results = []
    errors = []
    targets = [a["bundle_id"] for a in config_mod.apps(cfg)]
    if bundle_id:
        targets = [b for b in targets if b == bundle_id]

    for b in targets:
        st = storage_for(cfg, b)
        if st["mode"] != "server":
            continue
        try:
            _, adapter = _adapter_for_app(cfg, b, allow_loopback=allow_loopback)
            remote = storage_providers.list_packages(adapter, b, folder="packages")
            pulled = []
            for entry in remote:
                pkg_name = entry["name"]
                target_dir = os.path.join(dest, pkg_name)
                if os.path.exists(target_dir):
                    continue
                stage_dir = target_dir + ".partial"
                if os.path.exists(stage_dir):
                    shutil.rmtree(stage_dir, ignore_errors=True)
                storage_providers.download_package(adapter, entry["key"], stage_dir)
                # Mark as server only so inbox archives back to server and removes local copy.
                marker = os.path.join(stage_dir, ".threskor_server_origin.json")
                with open(marker, "w", encoding="utf-8") as fh:
                    json.dump({"bundle_id": b, "remote_key": entry["key"], "mode": "server"}, fh)
                os.rename(stage_dir, target_dir)
                pulled.append(pkg_name)
            _record_status(b, "synced", note="pulled %d package(s)" % len(pulled))
            results.append({"bundle_id": b, "provider": st["provider"], "pulled": pulled})
        except Exception as exc:
            reason = str(exc)
            _record_status(b, "error", note=reason)
            errors.append({"bundle_id": b, "provider": st["provider"], "code": "pull_failed", "message": reason, "recoverable": True})

    return {"partial": bool(errors), "results": results, "errors": errors}


def finish_server_package(
    bundle_id: str,
    package_dir: str,
    package_name: str,
    succeeded: bool,
    allow_loopback: bool = False,
) -> dict:
    """For server mode applications, archive the processed package on the server, delete the
    pending inbox key if pulled from server, and remove the temporary local folder."""
    cfg = config_mod.load()
    st = storage_for(cfg, bundle_id)
    if st["mode"] != "server":
        return {"handled": False}
    marker_path = os.path.join(package_dir, ".threskor_server_origin.json")
    remote_key = ""
    if os.path.isfile(marker_path):
        try:
            with open(marker_path, "r", encoding="utf-8") as fh:
                remote_key = str(json.load(fh).get("remote_key") or "")
        except Exception:
            remote_key = ""
        try:
            os.unlink(marker_path)
        except OSError:
            pass
    folder = "done" if succeeded else "failed"
    err = ""
    try:
        _, adapter = _adapter_for_app(cfg, bundle_id, allow_loopback=allow_loopback)
        key = storage_providers.upload_package(adapter, bundle_id, package_dir, package_name, folder=folder)
        if remote_key:
            try:
                adapter.delete_key(remote_key)
            except Exception:
                pass
        _record_status(bundle_id, "synced", note="archived to " + folder, last_key=key)
    except Exception as exc:
        err = str(exc)
        _record_status(bundle_id, "error", note=err)
    finally:
        # In server only mode, never leave a permanent local copy of the application package.
        shutil.rmtree(package_dir, ignore_errors=True)
    return {"handled": True, "archived_folder": folder, "error": err}


def safe_app_storage(bundle_id: str, cfg: dict | None = None) -> dict:
    """Return a secret free storage view for one application (safe for CLI and monitor)."""
    cfg = cfg if cfg is not None else config_mod.load()
    st = storage_for(cfg, bundle_id)
    prov = st["provider"]
    secret_keys = storage_catalog.secret_keys_for(prov) if prov else ()
    presence = storage_secrets.secret_presence(bundle_id, prov, secret_keys) if prov else {}
    all_status = _load_json(status_path(), {"apps": {}}).get("apps", {})
    app_st = all_status.get(bundle_id, {}) if isinstance(all_status, dict) else {}
    queued = pending_queue(bundle_id)
    sync_state = app_st.get("state", "")
    if st["mode"] == "mac":
        sync_state = "local_only"
    elif queued:
        sync_state = "retry_pending"
    elif not sync_state:
        sync_state = "not_synced"
    return {
        "bundle_id": bundle_id,
        "mode": st["mode"],
        "provider": prov,
        "fields": dict(st["fields"]),
        "secrets_present": presence,
        "sync_state": sync_state,
        "pending_retries": len(queued),
        "last_sync_at": app_st.get("updated_at", ""),
        "last_note": app_st.get("note", ""),
    }


def all_apps_storage(cfg: dict | None = None) -> dict:
    cfg = cfg if cfg is not None else config_mod.load()
    out = {}
    for a in config_mod.apps(cfg):
        b = a["bundle_id"]
        out[b] = safe_app_storage(b, cfg)
    return out
