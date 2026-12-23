"""Command line interface of Threskor."""

import argparse
import contextlib
import contextvars
import getpass
import json
import io
import os
import shutil
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import __version__, activity, apps as apps_mod, config as config_mod, jwt_es256, license_gate
from . import package_check, registry
from .apple import AppleClient
from .errors import AppleError, ConfigError, LicenseBlocked, PackageError, StateError, ThreskorError
from .mock_apple import MockAppleClient

TARGET_PYTHON = (3, 15)

PRIVACY = (
    "Privacy: Threskor keeps one hundred percent of your data on your computer and collects zero data. "
    "It contacts only App Store Connect, and only when you run a command that uses the network."
)


_OUT = contextvars.ContextVar("threskor_out", default=None)


def say(msg: str = "") -> None:
    """Print one line. Inside a concurrent inbox worker the line goes to that worker's own
    buffer, so the output of different applications is never interleaved."""
    sink = _OUT.get()
    print(msg, file=sink if sink is not None else sys.stdout)


def client_for(args, cfg):
    if getattr(args, "mock", False):
        return MockAppleClient()
    jwt_es256.check_key_file(os.path.expanduser(cfg["key_path"]))
    return AppleClient(os.path.expanduser(cfg["key_path"]), cfg["key_id"], cfg["issuer_id"])


def guard_license(cfg) -> None:
    decision = license_gate.evaluate(cfg)
    if not decision["allowed"]:
        raise LicenseBlocked(
            "Blocked by the license check: "
            + decision["reason"]
            + ". Personal use for your own apps stays free. Offering Threskor as a service to others "
            "needs a commercial license from Macrodark."
        )


def _require_safe_group(group: dict, role: str) -> dict:
    """Refuse non internal groups and groups with automatic or unknown distribution."""
    name = group.get("name", "")
    if group.get("internal") is not True:
        raise AppleError(
            "The %s group %s is not an internal TestFlight group. "
            "Threskor distributes only to internal groups." % (role, name)
        )
    auto = group.get("auto")
    if auto is True:
        raise AppleError(
            "The %s group %s has automatic distribution enabled (hasAccessToAllBuilds is true), "
            "which bypasses canary quarantine. Disable automatic distribution in App Store Connect."
            % (role, name)
        )
    if auto is not False:
        raise AppleError(
            "The %s group %s has an unknown automatic distribution setting (hasAccessToAllBuilds is missing). "
            "Threskor refuses to distribute to groups whose manual mode cannot be confirmed."
            % (role, name)
        )
    return group


def cmd_version(args) -> int:
    say("Threskor %s" % __version__)
    return 0


def cmd_privacy(args) -> int:
    say(PRIVACY)
    say("The license check also runs only on this computer and sends nothing anywhere.")
    return 0


def cmd_init(args) -> int:
    config_mod.ensure_home()
    if not os.path.exists(config_mod.config_path()):
        config_mod.save(dict(config_mod.DEFAULTS))
    os.makedirs(inbox_dir(), mode=0o700, exist_ok=True)
    say("Local folder ready: %s" % config_mod.home_dir())
    say("Inbox for bot packages: %s" % inbox_dir())
    say(PRIVACY)
    return 0


def _ask(prompt: str, current: str) -> str:
    suffix = " [%s]" % current if current else ""
    value = input("%s%s: " % (prompt, suffix)).strip()
    return value or current


def cmd_configure(args) -> int:
    cfg = config_mod.load()
    interactive = sys.stdin.isatty() and not args.non_interactive
    fields = {
        "key_path": args.key_path,
        "key_id": args.key_id,
        "issuer_id": args.issuer_id,
        "app_id": args.app_id,
        "canary_group": args.canary_group,
        "fleet_group": args.fleet_group,
        "platform": args.platform,
        "offering_mode": args.offering_mode,
        "commercial_license_path": args.commercial_license,
    }
    if interactive:
        say("Press Enter to keep the value in brackets. The key file is only referenced, never copied.")
        fields["key_path"] = fields["key_path"] or _ask("Path to your App Store Connect API key file (.p8)", cfg["key_path"])
        fields["key_id"] = fields["key_id"] or _ask("Key ID of that API key", cfg["key_id"])
        if not fields["issuer_id"]:
            entered = getpass.getpass("Issuer ID of your App Store Connect account (hidden, Enter keeps current): ").strip()
            fields["issuer_id"] = entered or cfg["issuer_id"]
        fields["canary_group"] = fields["canary_group"] or _ask("Name of the internal canary group", cfg["canary_group"])
        fields["fleet_group"] = fields["fleet_group"] or _ask("Name of the internal fleet group", cfg["fleet_group"])
    for key, value in fields.items():
        if value is not None and value != "":
            cfg[key] = os.path.abspath(os.path.expanduser(value)) if key in ("key_path", "commercial_license_path") else value
    cfg["platform"] = config_mod.validate_platform(cfg["platform"])
    if getattr(args, "inbox_workers", None) is not None:
        cfg["inbox_workers"] = config_mod.validate_workers(args.inbox_workers)
    chosen = dict(cfg)

    def change(stored):
        for key in list(fields) + ["platform", "inbox_workers"]:
            stored[key] = chosen[key]

    config_mod.update(change)
    path = config_mod.config_path()
    say("Configuration saved: %s" % path)
    say("The API key itself stays in the file you named. Threskor does not copy it.")
    return 0


def cmd_doctor(args) -> int:
    cfg = config_mod.load()
    problems = 0
    say("Threskor %s" % __version__)
    py_ver = sys.version.split()[0]
    if sys.version_info >= TARGET_PYTHON:
        say("Python %s (target %d.%d met)" % (py_ver, TARGET_PYTHON[0], TARGET_PYTHON[1]))
    else:
        say("Python %s (target is Python %d.%d)" % (py_ver, TARGET_PYTHON[0], TARGET_PYTHON[1]))
    try:
        say("openssl: %s" % jwt_es256.find_openssl())
    except ThreskorError as exc:
        problems += 1
        say("openssl: missing (%s)" % exc)
    if sys.platform == "darwin":
        cs = package_check.find_codesign()
        if cs:
            say("codesign: %s" % cs)
        else:
            problems += 1
            say("codesign: missing")
    else:
        say("codesign: unavailable outside macOS (Apple code signature checks run only on macOS)")
    say("Local folder: %s" % config_mod.home_dir())
    decision = license_gate.evaluate(cfg)
    say("License mode: %s, %s" % (decision["mode"], "allowed" if decision["allowed"] else "blocked"))
    if not decision["allowed"]:
        problems += 1
    if args.mock:
        say("Test mode: the local mock backend is used and no network call is made.")
    elif cfg["key_path"]:
        try:
            jwt_es256.check_key_file(os.path.expanduser(cfg["key_path"]))
            say("API key file: present and readable, permissions ok, format looks valid")
        except ThreskorError as exc:
            problems += 1
            say("API key file: %s" % exc)
        missing = [k for k in ("key_id", "issuer_id") if not cfg[k]]
        if missing:
            problems += 1
            say("Missing configuration: %s" % ", ".join(missing))
    else:
        say("API key file: not configured yet. Run: threskor configure")
    if args.check_apple:
        client = client_for(args, cfg)
        client.check_access()
        say("App Store Connect access: the key was accepted." if not args.mock else "Mock access: ok")
    say("Problems found: %d" % problems)
    return 0 if problems == 0 else 2


def cmd_license(args) -> int:
    cfg = config_mod.load()
    d = license_gate.evaluate(cfg)
    say("Mode: %s" % d["mode"])
    say("Decision: %s" % ("allowed" if d["allowed"] else "blocked"))
    say("Reason: %s" % d["reason"])
    return 0 if d["allowed"] else 4


def cmd_make_sums(args) -> int:
    out = package_check.write_sums(os.path.abspath(os.path.expanduser(args.folder)))
    say("Wrote %s" % out)
    return 0


def cmd_verify(args) -> int:
    info = package_check.verify(args.package)
    say("Package verified.")
    say("App bundle id: %s" % info["bundle_id"])
    say("Version %s, build %s" % (info["version"], info["build"]))
    say("Files checked: %d" % len(info["files_checked"]))
    say("SHA256 of the ipa: %s" % info["ipa_sha256"])
    sig = info.get("code_signature", {})
    if sig.get("valid") is True:
        say("Code signature: verified with codesign")
    else:
        say("Code signature: not verified (%s)" % sig.get("detail", "unknown"))
    return 0


def _resolve_app(client, cfg, info) -> str:
    settings = apps_mod.settings_for(cfg, info["bundle_id"])
    if settings["app_id"]:
        return settings["app_id"]
    return client.find_app(info["bundle_id"])["id"]


def _app_settings(cfg, bundle_id) -> dict:
    return apps_mod.settings_for(cfg, bundle_id)


def cmd_groups(args) -> int:
    cfg = config_mod.load()
    guard_license(cfg)
    client = client_for(args, cfg)
    settings = _app_settings(cfg, args.bundle_id)
    if settings["app_id"]:
        app_id = settings["app_id"]
    elif not args.bundle_id and len(config_mod.apps(cfg)) > 1:
        raise ConfigError("Several applications are configured. Name one with: threskor groups --bundle-id <bundle id>")
    elif not args.bundle_id and len(config_mod.apps(cfg)) == 1:
        only = config_mod.apps(cfg)[0]
        app_id = only["app_id"] or client.find_app(only["bundle_id"])["id"]
    else:
        app_id = client.find_app(args.bundle_id or "")["id"]
    for g in client.list_groups(app_id):
        kind = "internal" if g["internal"] else "external"
        if g["auto"] is True:
            auto = "automatic distribution"
        elif g["auto"] is False:
            auto = "manual distribution"
        else:
            auto = "unknown distribution"
        say("%s (%s, %s)" % (g["name"], kind, auto))
    return 0


def cmd_deliver(args) -> int:
    cfg = config_mod.load()
    guard_license(cfg)
    info = package_check.verify(args.package)
    say("Package verified: %s version %s build %s" % (info["bundle_id"], info["version"], info["build"]))
    app_cfg = _app_settings(cfg, info["bundle_id"])
    client = client_for(args, cfg)
    app_id = _resolve_app(client, cfg, info)
    canary = _require_safe_group(client.group_by_name(app_id, app_cfg["canary_group"]), "canary")
    entry = {
        "bundle_id": info["bundle_id"],
        "version": info["version"],
        "build": info["build"],
        "ipa_sha256": info["ipa_sha256"],
        "app_id": app_id,
        "upload_id": "",
        "state": "verified",
        "mock": bool(client.mock),
        "source": getattr(args, "source", "deliver") or "deliver",
    }
    provider = getattr(args, "provider", "") or ""
    if provider:
        entry["provider"] = provider
    registry.claim(entry)
    upload_id = client.upload_build(app_id, info["ipa"], info["version"], info["build"], app_cfg["platform"])
    say("Upload accepted by %s." % ("the local mock backend" if client.mock else "App Store Connect"))
    registry.update(info["bundle_id"], info["build"], "uploaded", upload_id=upload_id)
    deadline = time.time() + float(cfg["processing_timeout_minutes"]) * 60
    poll = 0 if client.mock else int(cfg["poll_seconds"])
    while True:
        st = client.upload_state(upload_id)
        say("Processing state: %s" % st["state"])
        if st["state"] in ("COMPLETE",):
            break
        if st["state"] in ("FAILED",):
            registry.update(info["bundle_id"], info["build"], "failed", note="; ".join(st["errors"])[:300])
            raise ThreskorError("The build could not be processed. %s" % "; ".join(st["errors"])[:300])
        if time.time() > deadline:
            registry.update(info["bundle_id"], info["build"], "processing")
            say("Still processing. Run threskor status later, then threskor canary.")
            return 0
        registry.update(info["bundle_id"], info["build"], "processing")
        time.sleep(poll)
    build = None
    for _ in range(20):
        build = client.find_build(app_id, info["version"], info["build"])
        if build and build.get("processing") == "VALID":
            break
        time.sleep(poll)
    if not build or build.get("processing") != "VALID":
        registry.update(info["bundle_id"], info["build"], "processing")
        state_label = build.get("processing") if build else "not visible yet"
        say("The build is not valid for distribution yet (%s). Run threskor canary later." % state_label)
        return 0
    registry.update(info["bundle_id"], info["build"], "processed", build_id=build["id"])
    client.add_build_to_group(canary["id"], build["id"])
    registry.update(info["bundle_id"], info["build"], "canary", note="assigned to canary group")
    say("Build %s is in quarantine in the internal canary group %s." % (info["build"], app_cfg["canary_group"]))
    say("Next: install it on the canary device, run the smoke test, then run threskor smoke with pass or fail.")
    return 0


def inbox_dir() -> str:
    return os.path.join(config_mod.home_dir(), "inbox")


def _processing_lock(home: str):
    """Hold the processing lock while this inbox run works, so migrations and updates know a
    run is active. If the lock cannot be taken, the run still continues."""
    from . import filelock, migrations
    stack = contextlib.ExitStack()
    try:
        stack.enter_context(filelock.locked(migrations.processing_lock_path(), timeout=30))
    except Exception:
        pass
    return stack


def _peek_bundle(folder: str) -> str:
    """Read the bundle id of a package without checking it, only to group packages by application.
    The full verification still runs later inside delivery."""
    try:
        ipa = package_check.find_ipa(folder)
        return package_check.read_ipa_info(ipa)["bundle_id"] or ""
    except Exception:
        return ""


def _claim_package(src: str, work: str, name: str) -> str | None:
    """Move a package out of the inbox with one atomic rename. If another bot already took it,
    return None so it is not processed twice."""
    target = os.path.join(work, name)
    if os.path.exists(target):
        target = "%s.%d.%d" % (target, os.getpid(), threading.get_ident())
    try:
        os.rename(src, target)
    except OSError:
        return None
    return target


def _move_aside(src: str, folder: str, name: str) -> None:
    target = os.path.join(folder, name)
    if os.path.exists(target):
        target = "%s.%d.%d" % (target, int(time.time()), os.getpid())
    shutil.move(src, target)


def cmd_inbox(args) -> int:
    """Process every delivery package that bots left in the local inbox.

    Packages of different applications run at the same time, with a configurable number of
    workers. Packages of the same application run one after another, in the planned order, so
    the builds of one application keep their order. Each package is claimed with an atomic
    rename, so two bots that run the inbox at the same time never process the same package.
    If one package or one application fails, the failure is recorded and moved aside, and the
    other packages and applications are still processed.
    """
    cfg = config_mod.load()
    guard_license(cfg)
    home = config_mod.home_dir()
    inbox = inbox_dir()
    done = os.path.join(home, "done")
    failed = os.path.join(home, "failed")
    work = os.path.join(home, "processing")
    config_mod.ensure_home()
    with _processing_lock(home):
        return _inbox_locked(args, cfg, home, inbox, done, failed, work)


def _inbox_locked(args, cfg, home, inbox, done, failed, work) -> int:
    for d in (inbox, done, failed, work):
        os.makedirs(d, mode=0o700, exist_ok=True)
    names = sorted(
        n for n in os.listdir(inbox)
        if os.path.isdir(os.path.join(inbox, n)) and not n.startswith(".") and not n.endswith(".partial")
    )
    if not names:
        say("The inbox is empty: %s" % inbox)
        return 0
    workers = getattr(args, "workers", None)
    workers = config_mod.validate_workers(workers if workers is not None else cfg.get("inbox_workers", 4))
    plan = None
    try:
        from .bot_link import plan_inbox
        plan = plan_inbox(inbox, names)
    except Exception:
        plan = None
    if plan is None:
        plan = [{"name": n, "ok": True, "reason": ""} for n in names]

    groups: dict = {}
    order = []
    claimed = []
    for item in plan:
        n = item["name"]
        taken = _claim_package(os.path.join(inbox, n), work, n)
        if taken is None:
            continue
        bundle = _peek_bundle(taken) or ("unreadable:" + n)
        if bundle not in groups:
            groups[bundle] = []
            order.append(bundle)
        groups[bundle].append((item, taken))
        claimed.append(n)
    if not claimed:
        say("The inbox packages are already being processed by another run.")
        return 0

    results = []
    results_lock = threading.Lock()

    def run_group(bundle):
        local = []
        for item, src in groups[bundle]:
            n = item["name"]
            provider = str(item.get("provider") or "")
            buf = io.StringIO()
            ok = True
            reason = ""
            real_bundle = "" if bundle.startswith("unreadable:") else bundle
            try:
                if not item["ok"]:
                    raise PackageError("Package %s was not accepted: %s" % (n, item["reason"]))
                ns = argparse.Namespace(package=src, mock=args.mock, provider=provider, source="inbox")
                token = _OUT.set(buf)
                try:
                    cmd_deliver(ns)
                finally:
                    _OUT.reset(token)
                _move_aside(src, done, n)
            except Exception as exc:
                if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                    raise
                ok = False
                reason = str(exc) if isinstance(exc, ThreskorError) else "unexpected %s" % exc.__class__.__name__
                buf.write("Package %s failed: %s\n" % (n, reason))
                try:
                    _move_aside(src, failed, n)
                except OSError:
                    pass
            activity.record({
                "package": n, "provider": provider, "bundle_id": real_bundle,
                "result": "done" if ok else "failed", "reason": reason[:300], "mock": bool(args.mock),
            })
            local.append({"name": n, "bundle_id": real_bundle, "ok": ok, "output": buf.getvalue()})
        with results_lock:
            results.extend(local)

    workers = max(1, min(workers, len(order)))
    if workers == 1:
        for bundle in order:
            run_group(bundle)
    else:
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="threskor-inbox") as pool:
            futures = [pool.submit(run_group, b) for b in order]
            for f in futures:
                f.result()

    by_name = {r["name"]: r for r in results}
    failures = 0
    per_app: dict = {}
    for n in claimed:
        r = by_name.get(n)
        if r is None:
            continue
        say("Inbox package: %s" % n)
        for line in r["output"].rstrip("\n").split("\n"):
            if line:
                say(line)
        label = r["bundle_id"] or "unknown application"
        per_app.setdefault(label, [0, 0])
        if r["ok"]:
            per_app[label][0] += 1
        else:
            failures += 1
            per_app[label][1] += 1
    say("Inbox processed: %d package(s), %d failed." % (len(claimed), failures))
    for label in sorted(per_app):
        ok_n, bad_n = per_app[label]
        say("  %s: %d done, %d failed." % (label, ok_n, bad_n))
    say("Applications handled: %d, workers used: %d." % (len(order), workers))
    return 0 if failures == 0 else 8


def _entry(args) -> dict:
    e = registry.find(args.bundle_id, args.build)
    if not e:
        raise StateError("Build %s of %s is not in the fleet registry." % (args.build, args.bundle_id))
    return e


def cmd_canary(args) -> int:
    cfg = config_mod.load()
    guard_license(cfg)
    e = _entry(args)
    app_cfg = _app_settings(cfg, e["bundle_id"])
    client = client_for(args, cfg)
    build = client.find_build(e["app_id"], e["version"], e["build"])
    if not build or build.get("processing") != "VALID":
        raise StateError("The build is not processed and valid yet.")
    group = _require_safe_group(client.group_by_name(e["app_id"], app_cfg["canary_group"]), "canary")
    registry.update(e["bundle_id"], e["build"], "processed", build_id=build["id"])
    client.add_build_to_group(group["id"], build["id"])
    registry.update(e["bundle_id"], e["build"], "canary", build_id=build["id"])
    say("Build %s is in the canary group %s." % (e["build"], app_cfg["canary_group"]))
    return 0


def cmd_smoke(args) -> int:
    cfg = config_mod.load()
    guard_license(cfg)
    e = _entry(args)
    if e.get("state") != "canary":
        raise StateError("The smoke test result can be recorded only while the build is in canary. Current state: %s" % e.get("state"))
    if args.result == "pass":
        registry.update(e["bundle_id"], e["build"], "canary_passed", note=args.note or "")
        say("Smoke test recorded as passed. Next: threskor release %s %s" % (e["bundle_id"], e["build"]))
    else:
        registry.update(e["bundle_id"], e["build"], "canary_failed", note=args.note or "")
        say("Smoke test recorded as failed. Next: threskor rollback %s %s" % (e["bundle_id"], e["build"]))
    return 0


def cmd_release(args) -> int:
    cfg = config_mod.load()
    guard_license(cfg)
    e = _entry(args)
    app_cfg = _app_settings(cfg, e["bundle_id"])
    if e.get("state") != "canary_passed":
        raise StateError("Only a build that passed the canary smoke test can go to the fleet. Current state: %s" % e.get("state"))
    client = client_for(args, cfg)
    fleet = _require_safe_group(client.group_by_name(e["app_id"], app_cfg["fleet_group"]), "fleet")
    client.add_build_to_group(fleet["id"], e["build_id"])
    previous = registry.last_stable_before(e["bundle_id"], e["build"])
    registry.update(e["bundle_id"], e["build"], "fleet", note="released to fleet group")
    say("Build %s is released to the internal fleet group %s." % (e["build"], app_cfg["fleet_group"]))
    if previous:
        say("Previous stable build in the registry: %s" % previous["build"])
    say("Threskor never submits an app for App Store review. That decision stays with the person who publishes.")
    return 0


def cmd_rollback(args) -> int:
    cfg = config_mod.load()
    guard_license(cfg)
    e = _entry(args)
    app_cfg = _app_settings(cfg, e["bundle_id"])
    state = e.get("state")
    if state == "fleet":
        raise StateError(
            "Build %s is an active stable fleet build and cannot be expired by rollback." % e["build"]
        )
    if state not in ("canary", "canary_passed", "canary_failed"):
        raise StateError(
            "Build %s cannot be rolled back from state %s." % (e["build"], state)
        )
    client = client_for(args, cfg)
    notes = []
    if e.get("build_id"):
        for name in (app_cfg["canary_group"], app_cfg["fleet_group"]):
            try:
                g = client.group_by_name(e["app_id"], name)
                client.remove_build_from_group(g["id"], e["build_id"])
            except ThreskorError as exc:
                notes.append("could not remove from %s: %s" % (name, exc))
        client.expire_build(e["build_id"])
        registry.update(e["bundle_id"], e["build"], "expired", note="defective build expired")
        notes.append("defective build expired")
    previous = registry.last_stable_before(e["bundle_id"], e["build"])
    if previous and previous.get("build_id"):
        fleet = _require_safe_group(client.group_by_name(e["app_id"], app_cfg["fleet_group"]), "fleet")
        client.add_build_to_group(fleet["id"], previous["build_id"])
        notes.append("previous stable build %s distributed again to %s" % (previous["build"], app_cfg["fleet_group"]))
    else:
        notes.append("no previous stable build is recorded; nothing was redistributed")
    registry.update(e["bundle_id"], e["build"], "rolled_back", note="; ".join(notes))
    say("Rollback recorded for build %s." % e["build"])
    for n in notes:
        say("  " + n.replace("  ", " "))
    say("Devices that already installed the defective build keep it until TestFlight offers the stable build again.")
    return 0


def cmd_status(args) -> int:
    builds = registry.load()["builds"]
    if args.bundle_id:
        builds = [b for b in builds if b.get("bundle_id") == args.bundle_id]
    if not builds:
        say("The fleet registry is empty.")
        return 0
    for b in builds:
        say("%s  version %s  build %s  state %s%s" % (
            b.get("bundle_id"), b.get("version"), b.get("build"), b.get("state"), "  (mock)" if b.get("mock") else ""))
    return 0


def cmd_apps(args) -> int:
    action = args.apps_action or "list"
    if action == "list":
        cfg = config_mod.load()
        listed = config_mod.apps(cfg)
        if cfg.get("app_id"):
            say("Single application setting: app id %s" % cfg["app_id"])
        if not listed:
            say("No applications are in the list. The single application setting is used.")
            return 0
        for a in listed:
            say("%s  app id %s  canary %s  fleet %s  platform %s%s" % (
                a["bundle_id"], a["app_id"] or "(lookup by bundle id)",
                a["canary_group"] or cfg["canary_group"], a["fleet_group"] or cfg["fleet_group"],
                a["platform"] or cfg["platform"], ("  name " + a["name"]) if a["name"] else ""))
        say("Applications in the list: %d" % len(listed))
        return 0
    bundle = (args.bundle_id or "").strip()
    if not bundle:
        raise ConfigError("Name the application with its bundle id.")
    if action == "add":
        entry = {"bundle_id": bundle, "app_id": args.app_id or "", "name": args.name or "",
                 "canary_group": args.canary_group or "", "fleet_group": args.fleet_group or "",
                 "platform": config_mod.validate_platform(args.platform) if args.platform else ""}

        def change(cfg):
            kept = [a for a in config_mod.apps(cfg) if a["bundle_id"] != bundle]
            old = config_mod.find_app(cfg, bundle)
            if old:
                for k, v in entry.items():
                    if not v and old.get(k):
                        entry[k] = old[k]
            kept.append(dict(entry))
            cfg["apps"] = sorted(kept, key=lambda a: a["bundle_id"])

        config_mod.update(change)
        say("Application saved: %s" % bundle)
        return 0
    if action == "remove":
        removed = []

        def change(cfg):
            before = config_mod.apps(cfg)
            cfg["apps"] = [a for a in before if a["bundle_id"] != bundle]
            removed.append(len(before) - len(cfg["apps"]))

        config_mod.update(change)
        if not removed or not removed[0]:
            raise ConfigError("The application %s is not in the list." % bundle)
        say("Application removed from the list: %s. Its recorded builds stay in the registry." % bundle)
        return 0
    raise ConfigError("Unknown apps action.")


def cmd_monitor(args) -> int:
    from . import monitor, monitor_strings

    host = args.host or monitor.DEFAULT_HOST
    if host not in monitor.LOOPBACK:
        raise ConfigError("The monitor listens only on this computer (127.0.0.1, ::1 or localhost).")
    lang = monitor_strings.choose_language(args.lang)
    try:
        return monitor.serve(host, args.port, lang, say)
    except OSError as exc:
        raise ConfigError("The monitor could not start on port %d: %s" % (args.port, exc.strerror or exc.__class__.__name__))


def cmd_migrate(args) -> int:
    from . import migrations

    if args.status:
        st = migrations.status()
        say("Configuration schema: %s (current %s)" % (st["config_schema"] if st["config_schema"] is not None else "absent", st["config_target"]))
        say("Registry schema: %s (current %s)" % (st["registry_schema"] if st["registry_schema"] is not None else "absent", st["registry_target"]))
        say("Backups: %s" % (", ".join(st["backups"]) if st["backups"] else "none"))
        return 0
    out = migrations.migrate_all()
    for r in out["results"]:
        say("%s: %s%s" % (r["file"], r["status"], (" (backup " + r["backup"] + ")") if r.get("backup") else ""))
    return 0


def cmd_contract(args) -> int:
    from . import contract

    info = contract.contract_info()
    if args.json:
        say(json.dumps(info, indent=2, sort_keys=True))
        return 0
    say("Threskor %s" % info["program_version"])
    say("Contract version: %s" % info["contract_version"])
    say("Supported contract versions: %s" % ", ".join(info["supported_contract_versions"]))
    say("Compatibility window: %s" % info["compatibility_window"])
    local = info["local_data"]
    say("Local data schemas: configuration %s, registry %s" % (
        local["config_schema"] if local["config_schema"] is not None else "absent",
        local["registry_schema"] if local["registry_schema"] is not None else "absent"))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="threskor", description="Threskor, an independent local delivery orchestrator.")
    p.add_argument("--version", action="version", version="Threskor %s" % __version__)
    sub = p.add_subparsers(dest="command", required=True)

    def add(name, func, help_text, mock=False):
        sp = sub.add_parser(name, help=help_text)
        sp.set_defaults(func=func)
        if mock:
            sp.add_argument("--mock", action="store_true", help="test mode: use the local mock backend, no network")
        return sp

    add("version", cmd_version, "show the version")
    add("privacy", cmd_privacy, "show the privacy principle")
    add("init", cmd_init, "create the local folder")
    c = add("configure", cmd_configure, "save the local configuration")
    c.add_argument("--key-path")
    c.add_argument("--key-id")
    c.add_argument("--issuer-id")
    c.add_argument("--app-id")
    c.add_argument("--canary-group")
    c.add_argument("--fleet-group")
    c.add_argument("--platform")
    c.add_argument("--offering-mode", choices=list(license_gate.MODES))
    c.add_argument("--commercial-license")
    c.add_argument("--non-interactive", action="store_true")
    c.add_argument("--inbox-workers", type=int, help="how many applications the inbox processes at the same time")
    d = add("doctor", cmd_doctor, "check the installation", mock=True)
    d.add_argument("--check-apple", action="store_true", help="also test access to App Store Connect")
    add("license", cmd_license, "show the license decision")
    m = add("make-sums", cmd_make_sums, "write SHA256SUMS for a package folder")
    m.add_argument("folder")
    v = add("verify", cmd_verify, "verify a delivery package")
    v.add_argument("package")
    g = add("groups", cmd_groups, "list the TestFlight groups of the app", mock=True)
    g.add_argument("--bundle-id")
    dl = add("deliver", cmd_deliver, "verify, upload, wait, and quarantine in the canary group", mock=True)
    dl.add_argument("package")
    ib = add("inbox", cmd_inbox, "process every package that a bot left in the local inbox", mock=True)
    ib.add_argument("--workers", type=int, help="how many applications to process at the same time")
    ap = add("apps", cmd_apps, "list, add or remove applications served at the same time")
    ap.add_argument("apps_action", nargs="?", choices=("list", "add", "remove"), default="list")
    ap.add_argument("bundle_id", nargs="?")
    ap.add_argument("--app-id")
    ap.add_argument("--name")
    ap.add_argument("--canary-group")
    ap.add_argument("--fleet-group")
    ap.add_argument("--platform")
    mo = add("monitor", cmd_monitor, "open the local visual monitor for the human supervisor")
    mo.add_argument("--port", type=int, default=8765)
    mo.add_argument("--host", default="127.0.0.1")
    mo.add_argument("--lang", help="language of the monitor texts, en or es")
    mg = add("migrate", cmd_migrate, "migrate local data to the current schema, with a backup")
    mg.add_argument("--status", action="store_true", help="only show the schema versions")
    ct = add("contract", cmd_contract, "show the stable contract version for bots and applications")
    ct.add_argument("--json", action="store_true")
    for name, func, help_text in (
        ("canary", cmd_canary, "assign a processed build to the canary group"),
        ("release", cmd_release, "release a build that passed the canary to the fleet group"),
        ("rollback", cmd_rollback, "expire a defective build and distribute the previous stable build again"),
    ):
        sp = add(name, func, help_text, mock=True)
        sp.add_argument("bundle_id")
        sp.add_argument("build")
    s = add("smoke", cmd_smoke, "record the result of the smoke test on the canary device")
    s.add_argument("bundle_id")
    s.add_argument("build")
    s.add_argument("result", choices=("pass", "fail"))
    s.add_argument("--note")
    st = add("status", cmd_status, "show the fleet registry")
    st.add_argument("--bundle-id")
    return p


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command not in ("version", "privacy"):
        try:
            from . import migrations
            if os.path.isdir(config_mod.home_dir()):
                migrations.migrate_all()
        except Exception:
            pass
    try:
        return int(args.func(args) or 0)
    except ThreskorError as exc:
        print("Error: %s" % exc, file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:
        print("Stopped.", file=sys.stderr)
        return 130
