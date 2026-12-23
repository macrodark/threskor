"""Local statistics for the visual monitor, computed only from local files.

Sources: the local fleet registry, the local configuration, the local activity log, the secret
free storage status and local Xcode or mock tester summaries. Nothing is collected from outside,
no personal data is read, and a problem in one application never removes the others from the
result.
"""

import datetime

from . import activity, config as config_mod, registry, storage_sync, testers, xcode_build

SUCCESS_STATES = ("fleet",)
FAILURE_STATES = ("failed", "canary_failed")
ACTIVE_STATES = ("verified", "uploaded", "processing", "processed", "canary", "canary_passed")


def _parse(ts):
    try:
        return datetime.datetime.strptime(str(ts), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
    except (TypeError, ValueError):
        return None


def _history(b):
    h = b.get("history")
    return [x for x in h if isinstance(x, dict)] if isinstance(h, list) else []


def _events(builds):
    out = []
    for b in builds:
        for h in _history(b):
            out.append({
                "at": str(h.get("at", "")),
                "state": str(h.get("state", "")),
                "build": str(b.get("build", "")),
                "version": str(b.get("version", "")),
                "note": str(h.get("note", "")),
            })
    out.sort(key=lambda e: e["at"])
    return out


def _count_events(events, states):
    return sum(1 for e in events if e["state"] in states)


def _safe_storage(bundle_id, cfg):
    try:
        return storage_sync.safe_app_storage(bundle_id, cfg)
    except Exception:
        return {
            "bundle_id": bundle_id,
            "mode": "mac",
            "provider": "",
            "fields": {},
            "secrets_present": {},
            "sync_state": "local_only",
            "pending_retries": 0,
            "last_sync_at": "",
            "last_note": "",
        }


def app_summary(bundle_id, builds, cfg, events_log):
    events = _events(builds)
    states = {s: 0 for s in registry.STATES}
    for b in builds:
        st = str(b.get("state", ""))
        states[st] = states.get(st, 0) + 1
    last = max([e["at"] for e in events] or [""])
    latest = None
    if builds:
        latest = max(builds, key=lambda b: max([str(h.get("at", "")) for h in _history(b)] or [""]))
    listed = config_mod.find_app(cfg, bundle_id) or {}
    providers = {}
    for b in builds:
        p = b.get("provider")
        if p:
            providers[str(p)] = providers.get(str(p), 0) + 1
    inbox_events = [a for a in events_log if a.get("bundle_id") == bundle_id]
    for a in inbox_events:
        if a.get("provider"):
            providers.setdefault(str(a["provider"]), 0)
    modes = sorted({"mock" if b.get("mock") else "real" for b in builds})
    storage = _safe_storage(bundle_id, cfg)
    return {
        "bundle_id": bundle_id,
        "name": listed.get("name", "") or "",
        "configured": bool(listed),
        "builds": len(builds),
        "states": states,
        "deliveries": _count_events(events, ("uploaded",)),
        "canary_assigned": _count_events(events, ("canary",)),
        "canary_passed": _count_events(events, ("canary_passed",)),
        "canary_failed": _count_events(events, ("canary_failed",)),
        "releases": _count_events(events, ("fleet",)),
        "rollbacks": _count_events(events, ("rolled_back",)),
        "failures": _count_events(events, FAILURE_STATES),
        "successes": sum(1 for b in builds if b.get("state") in SUCCESS_STATES),
        "active": sum(1 for b in builds if b.get("state") in ACTIVE_STATES),
        "last_activity": last,
        "current_state": str(latest.get("state", "")) if latest else "",
        "current_build": str(latest.get("build", "")) if latest else "",
        "current_version": str(latest.get("version", "")) if latest else "",
        "providers": providers,
        "inbox_packages": len(inbox_events),
        "modes": modes,
        "events": len(events),
        "storage_mode": storage["mode"],
        "storage_provider": storage["provider"],
        "storage_sync_state": storage["sync_state"],
        "storage_pending_retries": storage["pending_retries"],
    }


def _activity_over_time(events, days=14):
    today = datetime.datetime.now(datetime.timezone.utc).date()
    buckets = {}
    for i in range(days - 1, -1, -1):
        buckets[(today - datetime.timedelta(days=i)).isoformat()] = 0
    for e in events:
        dt = _parse(e["at"])
        if dt and dt.date().isoformat() in buckets:
            buckets[dt.date().isoformat()] += 1
    return [{"day": k, "events": v} for k, v in buckets.items()]


def _safe_load():
    problems = []
    try:
        cfg = config_mod.load()
    except Exception as exc:
        cfg = dict(config_mod.DEFAULTS)
        problems.append("configuration: %s" % exc)
    try:
        builds = registry.load()["builds"]
    except Exception as exc:
        builds = []
        problems.append("registry: %s" % exc)
    try:
        log = activity.read()
    except Exception:
        log = []
    return cfg, [b for b in builds if isinstance(b, dict)], log, problems


def _bundle_ids(cfg, builds, log):
    ids = [a["bundle_id"] for a in config_mod.apps(cfg)]
    for b in builds:
        bid = str(b.get("bundle_id") or "")
        if bid and bid not in ids:
            ids.append(bid)
    for a in log:
        bid = str(a.get("bundle_id") or "")
        if bid and bid not in ids:
            ids.append(bid)
    return ids


def overview():
    cfg, builds, log, problems = _safe_load()
    apps = []
    for bid in _bundle_ids(cfg, builds, log):
        try:
            apps.append(app_summary(bid, [b for b in builds if b.get("bundle_id") == bid], cfg, log))
        except Exception as exc:
            apps.append({"bundle_id": bid, "error": "statistics unavailable: %s" % exc.__class__.__name__,
                         "builds": 0, "states": {}, "providers": {}, "modes": [],
                         "storage_mode": "mac", "storage_provider": "", "storage_sync_state": "local_only",
                         "storage_pending_retries": 0})
    totals = {
        "applications": len(apps),
        "builds": len(builds),
        "releases": sum(a.get("releases", 0) for a in apps),
        "rollbacks": sum(a.get("rollbacks", 0) for a in apps),
        "failures": sum(a.get("failures", 0) for a in apps),
        "pending_retries": sum(a.get("storage_pending_retries", 0) for a in apps),
    }
    try:
        xcode_info = xcode_build.availability()
    except Exception:
        xcode_info = {"available": False, "platform": "", "version": "", "reason": ""}
    try:
        testers_info = testers.local_mock_summary()
    except Exception:
        testers_info = {"groups": [], "testers_count": 0}
    return {
        "generated_at": registry.now(),
        "applications": apps,
        "totals": totals,
        "configured_applications": len(config_mod.apps(cfg)),
        "inbox_workers": cfg.get("inbox_workers", 4),
        "xcode": {
            "available": bool(xcode_info.get("available")),
            "version": str(xcode_info.get("version", "")),
            "reason": str(xcode_info.get("reason", "")),
        },
        "testers": testers_info,
        "problems": problems,
    }


def detail(bundle_id):
    cfg, builds, log, problems = _safe_load()
    mine = [b for b in builds if b.get("bundle_id") == bundle_id]
    if bundle_id not in _bundle_ids(cfg, builds, log):
        return None
    summary = app_summary(bundle_id, mine, cfg, log)
    events = _events(mine)
    listed = config_mod.find_app(cfg, bundle_id) or {}
    build_rows = []
    for b in mine:
        build_rows.append({
            "build": str(b.get("build", "")),
            "version": str(b.get("version", "")),
            "state": str(b.get("state", "")),
            "ipa_sha256": str(b.get("ipa_sha256", "")),
            "app_id": str(b.get("app_id", "")),
            "mock": bool(b.get("mock")),
            "provider": str(b.get("provider", "") or ""),
            "source": str(b.get("source", "") or ""),
            "history": [{"at": str(h.get("at", "")), "state": str(h.get("state", "")),
                         "note": str(h.get("note", ""))} for h in _history(b)],
        })
    inbox = [{"at": str(a.get("at", "")), "package": str(a.get("package", "")),
              "provider": str(a.get("provider", "")), "result": str(a.get("result", "")),
              "reason": str(a.get("reason", "")), "mock": bool(a.get("mock"))}
             for a in log if a.get("bundle_id") == bundle_id]
    transitions = {}
    for e in events:
        transitions[e["state"]] = transitions.get(e["state"], 0) + 1
    storage = _safe_storage(bundle_id, cfg)
    try:
        xc_builds = xcode_build.recent_builds(bundle_id)
    except Exception:
        xc_builds = []
    try:
        app_testers = testers.local_mock_summary(bundle_id)
    except Exception:
        app_testers = {"groups": [], "testers_count": 0}
    return {
        "generated_at": registry.now(),
        "summary": summary,
        "storage": storage,
        "xcode_builds": xc_builds,
        "testers": app_testers,
        "settings": {
            "app_id": listed.get("app_id", "") or (str(mine[-1].get("app_id", "")) if mine else ""),
            "canary_group": listed.get("canary_group", "") or cfg.get("canary_group", ""),
            "fleet_group": listed.get("fleet_group", "") or cfg.get("fleet_group", ""),
            "platform": listed.get("platform", "") or cfg.get("platform", ""),
        },
        "builds": build_rows,
        "timeline": events,
        "transitions": transitions,
        "activity_over_time": _activity_over_time(events),
        "inbox_activity": inbox,
        "problems": problems,
    }
