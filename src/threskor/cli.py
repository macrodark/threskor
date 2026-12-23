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
from . import assignments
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
    if cfg.get("real_upload_authorized") is False:
        raise ConfigError(
            "Real App Store Connect access is switched off by the owner. Use --mock, or turn on the real "
            "TestFlight upload switch in settings. | El acceso real a App Store Connect esta apagado por el "
            "dueno. Usa --mock, o enciende el interruptor de subida real a TestFlight en settings."
        )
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
    if args.bundle_id:
        with _guard(args.bundle_id, "status", "read_groups"):
            return _groups_locked(args, cfg)
    return _groups_locked(args, cfg)


def _groups_locked(args, cfg) -> int:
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
    with _guard(info["bundle_id"], "deliver", "deliver_testflight_upload"):
        return _deliver_locked(args, cfg, info)


def _deliver_locked(args, cfg, info) -> int:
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


_OWNER_APPROVAL = {"active": False}


class _Held(Exception):
    """Internal marker: the package was moved to the held folder."""



def held_dir() -> str:
    return os.path.join(config_mod.home_dir(), "held")


def _guard(bundle_id, permission, operation):
    """Assignment lock for one operation on one application. The owner passes."""
    return assignments.guard(bundle_id or "", permission, operation)


def _testers_bundle(cfg, bundle_id):
    if bundle_id:
        return bundle_id
    listed = config_mod.apps(cfg)
    if len(listed) == 1:
        return listed[0]["bundle_id"]
    return ""


def _package_token(folder: str) -> str:
    """Authenticated bot identity of an inbox package: the file bot.token inside it."""
    try:
        with open(os.path.join(folder, "bot.token"), "r", encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _inbox_decision(folder: str, bundle_id: str):
    """Return (identity, hold_reason). identity None means the owner."""
    if _OWNER_APPROVAL["active"]:
        return None, ""
    tok = _package_token(folder)
    if tok:
        return assignments.identity_from_token(tok), ""
    runner = assignments.current_identity()
    if runner is not None:
        return runner, ""
    return None, "no bot identity"


def cmd_inbox_held(args) -> int:
    folder = held_dir()
    names = sorted(os.listdir(folder)) if os.path.isdir(folder) else []
    names = [n for n in names if os.path.isdir(os.path.join(folder, n))]
    if not names:
        say("No packages are waiting for the owner.")
        return 0
    for n in names:
        say("%s  application %s" % (n, _peek_bundle(os.path.join(folder, n)) or "unknown"))
    say("Waiting for the owner: %d package(s)." % len(names))
    return 0


def cmd_inbox_approve(args) -> int:
    """The owner approves waiting packages. A bot can never approve."""
    if assignments.current_identity() is not None:
        raise assignments.AssignmentRejected("not_assigned", "")
    home = config_mod.home_dir()
    held = held_dir()
    inbox = inbox_dir()
    os.makedirs(inbox, mode=0o700, exist_ok=True)
    wanted = list(getattr(args, "approve", None) or [])
    names = sorted(os.listdir(held)) if os.path.isdir(held) else []
    moved = []
    for n in names:
        if wanted and n not in wanted:
            continue
        src = os.path.join(held, n)
        if not os.path.isdir(src):
            continue
        target = os.path.join(inbox, n)
        if os.path.exists(target):
            target = "%s.%d" % (target, int(time.time()))
        os.rename(src, target)
        moved.append(os.path.basename(target))
    if not moved:
        say("No packages are waiting for the owner.")
        return 0
    say("Approved by the owner: %d package(s)." % len(moved))
    args.only_names = moved
    _OWNER_APPROVAL["active"] = True
    try:
        return cmd_inbox(args)
    finally:
        _OWNER_APPROVAL["active"] = False


def _inbox_dispatch(args) -> int:
    if getattr(args, "held", False):
        return cmd_inbox_held(args)
    if getattr(args, "approve", None) is not None:
        return cmd_inbox_approve(args)
    return cmd_inbox(args)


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


def _move_aside(src: str, folder: str, name: str) -> str:
    target = os.path.join(folder, name)
    if os.path.exists(target):
        target = "%s.%d.%d" % (target, int(time.time()), os.getpid())
    shutil.move(src, target)
    return target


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
    if getattr(args, "sync", False):
        from . import storage_sync
        pull_res = storage_sync.pull_server_packages(inbox_dest=inbox)
        for err in pull_res.get("errors", []):
            say("Server pull warning for %s: %s" % (err.get("bundle_id"), err.get("message")))
    names = sorted(
        n for n in os.listdir(inbox)
        if os.path.isdir(os.path.join(inbox, n)) and not n.startswith(".") and not n.endswith(".partial")
    )
    only = getattr(args, "only_names", None)
    if only is not None:
        names = [n for n in names if n in only]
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
            held_now = False
            ident, hold = _inbox_decision(src, real_bundle)
            try:
                if hold:
                    held_now = True
                    os.makedirs(held_dir(), mode=0o700, exist_ok=True)
                    _move_aside(src, held_dir(), n)
                    buf.write("Package %s is waiting for the owner: the package has no bot identity. "
                              "It is kept on hold and is not lost. | El paquete %s espera al dueno: no tiene "
                              "identidad de bot. Queda en espera y no se pierde.\n" % (n, n))
                    raise _Held()
                if not item["ok"]:
                    raise PackageError("Package %s was not accepted: %s" % (n, item["reason"]))
                ns = argparse.Namespace(package=src, mock=args.mock, provider=provider, source="inbox")
                token = _OUT.set(buf)
                try:
                    with assignments.identity(ident):
                        cmd_deliver(ns)
                finally:
                    _OUT.reset(token)
                from . import storage_sync
                app_storage = storage_sync.storage_for(cfg, real_bundle) if real_bundle else {"mode": "mac"}
                if app_storage.get("mode") == "server":
                    fin = storage_sync.finish_server_package(real_bundle, src, n, succeeded=True)
                    if fin.get("error"):
                        buf.write("Server archive warning: %s\n" % fin["error"])
                else:
                    moved = _move_aside(src, done, n)
                    if app_storage.get("mode") == "dual":
                        rep = storage_sync.replicate_after_delivery(real_bundle, moved, n)
                        if rep.get("replicated"):
                            buf.write("Server copy synced: %s\n" % rep.get("key", ""))
                        elif rep.get("queued"):
                            buf.write("Server copy failed and was queued for retry: %s\n" % rep.get("error", ""))
            except Exception as exc:
                if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                    raise
                if isinstance(exc, _Held):
                    ok = None
                elif isinstance(exc, assignments.AssignmentRejected):
                    ok = None
                    reason = str(exc)
                    buf.write("Package %s was refused by the assignment lock and is kept on hold: %s\n" % (n, reason))
                    try:
                        os.makedirs(held_dir(), mode=0o700, exist_ok=True)
                        _move_aside(src, held_dir(), n)
                    except OSError:
                        pass
                else:
                  ok = False
                  reason = str(exc) if isinstance(exc, ThreskorError) else "unexpected %s" % exc.__class__.__name__
                  buf.write("Package %s failed: %s\n" % (n, reason))
                if ok is False:
                  try:
                    from . import storage_sync
                    app_storage = storage_sync.storage_for(cfg, real_bundle) if real_bundle else {"mode": "mac"}
                    if app_storage.get("mode") == "server":
                        storage_sync.finish_server_package(real_bundle, src, n, succeeded=False)
                    else:
                        _move_aside(src, failed, n)
                  except OSError:
                    pass
            activity.record({
                "package": n, "provider": provider, "bundle_id": real_bundle,
                "result": "held" if ok is None else ("done" if ok else "failed"),
                "reason": reason[:300], "mock": bool(args.mock),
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
    held_count = 0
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
        if r["ok"] is None:
            held_count += 1
        elif r["ok"]:
            per_app[label][0] += 1
        else:
            failures += 1
            per_app[label][1] += 1
    say("Inbox processed: %d package(s), %d failed." % (len(claimed) - held_count, failures))
    if held_count:
        say("Waiting for the owner in %s: %d package(s). Approve them with: threskor inbox --approve" % (held_dir(), held_count))
        say("En espera del dueno: %d paquete(s). Apruebalos con: threskor inbox --approve" % held_count)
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
    with _guard(args.bundle_id, "deliver", "canary"):
        return _cmd_canary_locked(args, cfg)


def _cmd_canary_locked(args, cfg) -> int:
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
    with _guard(args.bundle_id, "deliver", "smoke"):
        return _cmd_smoke_locked(args, cfg)


def _cmd_smoke_locked(args, cfg) -> int:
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
    with _guard(args.bundle_id, "deliver", "release"):
        return _cmd_release_locked(args, cfg)


def _cmd_release_locked(args, cfg) -> int:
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
    with _guard(args.bundle_id, "deliver", "rollback"):
        return _cmd_rollback_locked(args, cfg)


def _cmd_rollback_locked(args, cfg) -> int:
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
    if args.bundle_id:
        with _guard(args.bundle_id, "status", "read_status"):
            return _status_locked(args)
    allowed = assignments.check_read_all("read_status")
    return _status_locked(args, allowed)


def _status_locked(args, allowed=None) -> int:
    builds = registry.load()["builds"]
    if args.bundle_id:
        builds = [b for b in builds if b.get("bundle_id") == args.bundle_id]
    elif allowed is not None:
        builds = [b for b in builds if b.get("bundle_id") in allowed]
    if not builds:
        say("The fleet registry is empty.")
        return 0
    for b in builds:
        say("%s  version %s  build %s  state %s%s" % (
            b.get("bundle_id"), b.get("version"), b.get("build"), b.get("state"), "  (mock)" if b.get("mock") else ""))
    return 0


def cmd_apps(args) -> int:
    action = args.apps_action or "list"
    bundle = (args.bundle_id or "").strip()
    if action == "list":
        allowed = assignments.check_read_all("apps list")
    elif bundle:
        with _guard(bundle, "apps", "apps " + action):
            return _cmd_apps_locked(args)
    return _cmd_apps_locked(args, allowed if action == "list" else None)


def _cmd_apps_locked(args, allowed=None) -> int:
    action = args.apps_action or "list"
    if action == "list":
        cfg = config_mod.load()
        listed = config_mod.apps(cfg)
        if allowed is not None:
            listed = [a for a in listed if a["bundle_id"] in allowed]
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
                if isinstance(old.get("storage"), dict):
                    entry["storage"] = dict(old["storage"])
                if isinstance(old.get("xcode"), dict):
                    entry["xcode"] = dict(old["xcode"])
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
        return monitor.serve(host, args.port, lang, say, allow_setup=bool(getattr(args, "allow_setup", False)))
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



def _parse_kv_list(items) -> dict:
    out = {}
    for raw in items or []:
        if "=" not in raw:
            raise ConfigError("Expected key=value format, got: %s" % raw)
        k, v = raw.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def _storage_wizard(bundle_arg: str | None, lang_arg: str | None) -> int:
    from . import storage_catalog, storage_sync

    lang = storage_catalog.normalize_lang(lang_arg or os.environ.get("THRESKOR_LANG"))
    cat = storage_catalog.localized_catalog(lang)
    es = lang == "es"
    say("Asistente de ubicación de aplicaciones de Threskor" if es else "Threskor application location assistant")
    bundle = (bundle_arg or "").strip() or _ask("Identificador del bundle (ejemplo com.example.app)" if es else "Application bundle id (example com.example.app)", "")
    if not bundle:
        raise ConfigError("Name the application with its bundle id.")

    say("")
    say("Elige dónde vive la aplicación:" if es else "Choose where the application lives:")
    modes = cat["modes"]
    for idx, m in enumerate(modes, 1):
        say("  %d. %s: %s" % (idx, m["name"], m["summary"]))
    choice = _ask("Número de modo (1 a 3)" if es else "Mode number (1 to 3)", "1")
    try:
        mode = modes[int(choice) - 1]["id"]
    except (ValueError, IndexError):
        raise ConfigError("Invalid mode choice.")

    if mode == "mac":
        storage_sync.configure_app_storage(bundle, "mac")
        say(("Guardado: %s vive solo en esta Mac." if es else "Saved: %s lives only on this Mac.") % bundle)
        return 0

    say("")
    say("Elige tu proveedor de servidor:" if es else "Choose your server provider:")
    provs = cat["providers"]
    for idx, p in enumerate(provs, 1):
        say("  %d. %s: %s" % (idx, p["name"], p["summary"]))
    pchoice = _ask("Número de proveedor (1 a %d)" % len(provs) if es else "Provider number (1 to %d)" % len(provs), "1")
    try:
        prov = provs[int(pchoice) - 1]
    except (ValueError, IndexError):
        raise ConfigError("Invalid provider choice.")

    say("")
    say(("Campos para %s:" if es else "Fields for %s:") % prov["name"])
    fields = {}
    secs = {}
    for f in prov["fields"]:
        say("  %s (%s)" % (f["label"], f["hint"]))
        if f["secret"]:
            val = getpass.getpass("  %s (oculto, Enter para omitir): " % f["label"] if es else "  %s (hidden, Enter to skip): " % f["label"]).strip()
            if val:
                secs[f["key"]] = val
        elif f["autofill"]:
            val = _ask("  %s (Enter para llenado automático)" % f["label"] if es else "  %s (Enter for automatic fill)" % f["label"], "")
            if val:
                fields[f["key"]] = val
        else:
            val = _ask("  %s" % f["label"], "")
            if val:
                fields[f["key"]] = val

    storage_sync.configure_app_storage(bundle, mode, provider=prov["id"], fields=fields, secrets=secs)
    auto_ans = _ask("¿Intentar llenar automáticamente campos vacíos desde la API? (s/n)" if es else "Try filling empty fields automatically from the provider API? (y/n)", "s" if es else "y").lower()
    if auto_ans in ("s", "si", "sí", "y", "yes"):
        try:
            res = storage_sync.autofill_app_storage(bundle, apply=True)
            if res["discovered"]:
                say(("Campos llenados automáticamente: %s" if es else "Fields filled automatically: %s") % ", ".join("%s=%s" % (k, v) for k, v in res["discovered"].items()))
            else:
                say("Conexión verificada. No había campos vacíos." if es else "Connection verified. No empty fields needed fill.")
        except Exception as exc:
            say(("No se pudo llenar automáticamente: %s" if es else "Automatic fill could not complete: %s") % exc)
    say(("Configuración guardada para %s." if es else "Location settings saved for %s.") % bundle)
    return 0


def cmd_storage(args) -> int:
    from . import storage_catalog, storage_sync

    if getattr(args, "bundle_id_opt", None) and not args.bundle_id:
        args.bundle_id = args.bundle_id_opt
    action = args.storage_action or "show"
    ident = assignments.current_identity()
    bundle = (args.bundle_id or "").strip()
    if ident is not None and action != "providers":
        if bundle:
            with _guard(bundle, "storage", "storage " + action):
                return _cmd_storage_locked(args)
        if action == "show":
            allowed = assignments.check_read_all("storage show")
            return _cmd_storage_locked(args, allowed)
        assignments.record_rejection(ident.get("bot", ""), "", "storage " + action, "not_assigned")
        raise assignments.AssignmentRejected("not_assigned", "")
    return _cmd_storage_locked(args)


def _cmd_storage_locked(args, allowed=None) -> int:
    from . import storage_catalog, storage_sync

    action = args.storage_action or "show"
    if action == "providers":
        cat = storage_catalog.localized_catalog(args.lang or os.environ.get("THRESKOR_LANG") or "en")
        if args.json:
            say(json.dumps(cat, indent=2, ensure_ascii=False))
            return 0
        say("Storage modes:")
        for m in cat["modes"]:
            say("  %s (%s): %s" % (m["id"], m["name"], m["summary"]))
        say("Providers:")
        for p in cat["providers"]:
            fnames = ", ".join(f["key"] + (" [secret]" if f["secret"] else "") for f in p["fields"])
            say("  %s (%s): %s" % (p["id"], p["name"], fnames))
        return 0

    if action == "show":
        if args.bundle_id:
            data = storage_sync.safe_app_storage(args.bundle_id)
            if args.json:
                say(json.dumps(data, indent=2, ensure_ascii=False))
                return 0
            say("%s  mode %s  provider %s  sync %s  retries %d" % (
                data["bundle_id"], data["mode"], data["provider"] or "none", data["sync_state"], data["pending_retries"]
            ))
            for k, v in sorted(data["fields"].items()):
                say("  field %s = %s" % (k, v))
            for k, present in sorted(data["secrets_present"].items()):
                say("  secret %s = %s" % (k, "configured" if present else "missing"))
            return 0
        all_st = storage_sync.all_apps_storage()
        if allowed is not None:
            all_st = {k: v for k, v in all_st.items() if k in allowed}
        if args.json:
            say(json.dumps(all_st, indent=2, ensure_ascii=False))
            return 0
        if not all_st:
            say("No applications are configured yet. Default mode is mac.")
            return 0
        for bid, data in sorted(all_st.items()):
            say("%s  mode %s  provider %s  sync %s  retries %d" % (
                bid, data["mode"], data["provider"] or "none", data["sync_state"], data["pending_retries"]
            ))
        return 0

    if action == "set":
        if not args.bundle_id:
            raise ConfigError("Name the application with its bundle id.")
        if not args.mode:
            raise ConfigError("Specify --mode mac, server or dual.")
        fields = _parse_kv_list(args.field)
        secs = _parse_kv_list(args.secret)
        if args.secret_stdin:
            secs[args.secret_stdin.strip()] = sys.stdin.read().strip()
        st = storage_sync.configure_app_storage(
            args.bundle_id, args.mode, provider=args.provider or "", fields=fields, secrets=secs
        )
        if args.json:
            say(json.dumps(st, indent=2, ensure_ascii=False))
        else:
            say("Storage updated for %s: mode %s%s" % (
                st["bundle_id"], st["mode"], (" provider " + st["provider"]) if st["provider"] else ""
            ))
        return 0

    if action == "autofill":
        if not args.bundle_id:
            raise ConfigError("Name the application with its bundle id.")
        res = storage_sync.autofill_app_storage(args.bundle_id, apply=not args.dry_run)
        if args.json:
            say(json.dumps(res, indent=2, ensure_ascii=False))
        else:
            if res["discovered"]:
                say("Discovered fields for %s: %s" % (
                    args.bundle_id, ", ".join("%s=%s" % (k, v) for k, v in res["discovered"].items())
                ))
            else:
                say("Provider connection succeeded for %s. No empty fields needed fill." % args.bundle_id)
            if res["buckets"]:
                say("Available containers or buckets: %s" % ", ".join(res["buckets"]))
        return 0

    if action == "wizard":
        return _storage_wizard(args.bundle_id, args.lang)

    if action == "push":
        if not args.bundle_id or not args.package:
            raise ConfigError("Usage: threskor storage push <bundle_id> <package_dir>")
        out = storage_sync.push_package_to_server(args.bundle_id, args.package)
        if args.json:
            say(json.dumps(out, indent=2, ensure_ascii=False))
        else:
            say("Uploaded %s to %s (%s)" % (out["package"], out["provider"], out["key"]))
        return 0

    if action == "retry":
        out = storage_sync.retry_pending_copies(args.bundle_id or None)
        if args.json:
            say(json.dumps(out, indent=2, ensure_ascii=False))
        else:
            say("Retries completed: %d synced, %d failed." % (len(out["results"]), len(out["errors"])))
        return 8 if out["partial"] else 0

    if action == "sync":
        pulled = storage_sync.pull_server_packages(args.bundle_id or None)
        retried = storage_sync.retry_pending_copies(args.bundle_id or None)
        combined = {"partial": bool(pulled["partial"] or retried["partial"]), "pulled": pulled, "retried": retried}
        if args.json:
            say(json.dumps(combined, indent=2, ensure_ascii=False))
        else:
            n_pulled = sum(len(r.get("pulled", [])) for r in pulled["results"])
            say("Storage sync finished: %d pulled, %d retried, %d error(s)." % (
                n_pulled, len(retried["results"]), len(pulled["errors"]) + len(retried["errors"])
            ))
        return 8 if combined["partial"] else 0

    raise ConfigError("Unknown storage action.")


def cmd_build(args) -> int:
    from . import xcode_build

    if args.check:
        avail = xcode_build.availability()
        if args.json:
            say(json.dumps(avail, indent=2))
        else:
            if avail["available"]:
                say("Xcode build tools ready: %s (%s)" % (avail["xcodebuild"], avail["version"] or "installed"))
            else:
                say("Xcode build tools not available: %s" % avail["reason"])
        return 0 if avail["available"] else 3

    if not args.project or not args.scheme:
        raise ConfigError("Usage: threskor build <project_or_workspace> --scheme <scheme>")
    if assignments.current_identity() is not None and not getattr(args, "bundle_id", None):
        ident = assignments.current_identity()
        assignments.record_rejection(ident.get("bot", ""), "", "build", "not_assigned")
        raise assignments.AssignmentRejected("not_assigned", "")
    if assignments.current_identity() is not None:
        with _guard(args.bundle_id, "build", "build"):
            return _cmd_build_locked(args, xcode_build)
    return _cmd_build_locked(args, xcode_build)


def _cmd_build_locked(args, xcode_build) -> int:
    out = xcode_build.build_and_package(
        project_path=args.project,
        scheme=args.scheme,
        output_dir=args.output or None,
        export_options_plist=args.export_options or "",
        configuration=args.configuration or "Release",
        destination=args.destination or "generic/platform=iOS",
        team_id=args.team_id or "",
        export_method=args.export_method or "app-store-connect",
    )
    info = out["info"]
    expected = getattr(args, "bundle_id", None)
    if expected and info["bundle_id"] != expected:
        raise ConfigError("The built package belongs to %s, not to %s." % (info["bundle_id"], expected))
    say("Build verified: %s version %s build %s" % (info["bundle_id"], info["version"], info["build"]))
    say("Delivery package: %s" % out["package_dir"])
    if args.deliver:
        ns = argparse.Namespace(package=out["package_dir"], mock=args.mock, provider="xcode", source="build")
        return cmd_deliver(ns)
    return 0


def cmd_testers(args) -> int:
    from . import testers

    cfg = config_mod.load()
    guard_license(cfg)
    client = client_for(args, cfg)
    if getattr(args, "group_opt", None) and not args.group:
        args.group = args.group_opt
    action = args.testers_action or "list"
    bundle = _testers_bundle(cfg, args.bundle_id)
    if assignments.current_identity() is not None and not bundle:
        ident = assignments.current_identity()
        assignments.record_rejection(ident.get("bot", ""), "", "testers " + action, "not_assigned")
        raise assignments.AssignmentRejected("not_assigned", "")
    with _guard(bundle, "testers", "testers " + action):
        return _cmd_testers_locked(args, cfg, client, testers)


def _cmd_testers_locked(args, cfg, client, testers) -> int:
    action = args.testers_action or "list"
    if action == "groups":
        groups = testers.list_groups(client, cfg, args.bundle_id)
        if args.json:
            say(json.dumps(groups, indent=2))
            return 0
        for g in groups:
            say("%s (%s)" % (g["name"], "internal" if g["internal"] else "external"))
        return 0
    if action == "list":
        rows = testers.list_testers(client, cfg, args.bundle_id, group_name=args.group or "")
        if args.json:
            say(json.dumps(rows, indent=2))
            return 0
        if not rows:
            say("No testers recorded.")
            return 0
        for t in rows:
            full = (" ".join(x for x in (t.get("first_name"), t.get("last_name")) if x)).strip()
            say("%s%s" % (t["email"], ("  " + full) if full else ""))
        return 0
    if action == "add":
        t = testers.add_tester(
            client, cfg, args.email,
            first_name=args.first_name or "",
            last_name=args.last_name or "",
            bundle_id=args.bundle_id,
            group_name=args.group or "",
        )
        say("Tester added: %s" % t["email"])
        return 0
    if action == "assign":
        t = testers.assign_tester(client, cfg, args.email, args.group or "", bundle_id=args.bundle_id)
        say("Tester %s assigned to group %s." % (t["email"], args.group))
        return 0
    if action == "remove":
        t = testers.remove_tester(client, cfg, args.email, bundle_id=args.bundle_id, group_name=args.group or "")
        if args.group:
            say("Tester %s removed from group %s." % (t["email"], args.group))
        else:
            say("Tester removed: %s" % t["email"])
        return 0
    raise ConfigError("Unknown testers action.")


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
    ib = add("inbox", _inbox_dispatch, "process every package that a bot left in the local inbox", mock=True)
    ib.add_argument("--held", action="store_true", help="list the packages waiting for the owner")
    ib.add_argument("--approve", nargs="*", default=None, metavar="PACKAGE",
                    help="owner only: deliver the waiting packages, all of them or the named ones")
    ib.add_argument("--workers", type=int, help="how many applications to process at the same time")
    ib.add_argument("--sync", action="store_true", help="pull waiting packages from configured servers before processing")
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
    mo.add_argument("--allow-setup", action="store_true", help="enable local CSRF protected storage setup panel on loopback")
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

    sg = add("storage", cmd_storage, "configure application location mode (mac, server or dual) and server providers")
    sg.add_argument("storage_action", nargs="?", choices=("providers", "show", "set", "autofill", "wizard", "push", "sync", "retry"), default="show")
    sg.add_argument("bundle_id", nargs="?")
    sg.add_argument("package", nargs="?")
    sg.add_argument("--bundle-id", dest="bundle_id_opt")
    sg.add_argument("--mode", choices=("mac", "server", "dual"))
    sg.add_argument("--provider")
    sg.add_argument("--field", action="append", default=[], help="non secret provider field as key=value (repeatable)")
    sg.add_argument("--secret", action="append", default=[], help="secret provider field as key=value (repeatable)")
    sg.add_argument("--secret-stdin", help="read one secret value from standard input for the named key")
    sg.add_argument("--dry-run", action="store_true")
    sg.add_argument("--lang", help="language for wizard and provider descriptions, en or es")
    sg.add_argument("--json", action="store_true")

    bd = add("build", cmd_build, "build and sign an ipa locally with Xcode on macOS", mock=True)
    bd.add_argument("project", nargs="?")
    bd.add_argument("--scheme")
    bd.add_argument("--configuration", default="Release")
    bd.add_argument("--destination", default="generic/platform=iOS")
    bd.add_argument("--export-options")
    bd.add_argument("--export-method", default="app-store-connect")
    bd.add_argument("--team-id")
    bd.add_argument("--output")
    bd.add_argument("--deliver", action="store_true", help="deliver the verified package after building")
    bd.add_argument("--bundle-id", help="application the bot is building; required when a bot builds")
    bd.add_argument("--check", action="store_true", help="check whether Xcode build tools are available")
    bd.add_argument("--json", action="store_true")

    ts = add("testers", cmd_testers, "manage TestFlight beta testers and groups", mock=True)
    ts.add_argument("testers_action", nargs="?", choices=("list", "add", "assign", "remove", "groups"), default="list")
    ts.add_argument("email", nargs="?")
    ts.add_argument("group", nargs="?")
    ts.add_argument("--bundle-id")
    ts.add_argument("--first-name")
    ts.add_argument("--last-name")
    ts.add_argument("--group", dest="group_opt")
    ts.add_argument("--json", action="store_true")

    st = add("status", cmd_status, "show the fleet registry")
    st.add_argument("--bundle-id")

    from . import owner_commands
    tk = add("tokens", owner_commands.cmd_tokens, "owner: create, list and revoke bot API tokens")
    tk.add_argument("tokens_action", nargs="?", choices=("list", "create", "revoke"), default="list")
    tk.add_argument("token_id", nargs="?")
    tk.add_argument("--bot")
    tk.add_argument("--apps", help="applications allowed, separated by commas; empty means all")
    tk.add_argument("--permissions", help="permissions, separated by commas; empty means all")
    tk.add_argument("--expires", help="expiry date, for example 2027-01-31")
    tk.add_argument("--json", action="store_true")
    asn = add("assign", owner_commands.cmd_assign, "owner: assign, reassign or release applications, and list assignments")
    asn.add_argument("assign_action", nargs="?", choices=("list", "set", "release", "rejections"), default="list")
    asn.add_argument("bundle_id", nargs="?")
    asn.add_argument("--bot")
    asn.add_argument("--permissions")
    asn.add_argument("--json", action="store_true")
    fn = add("functionality", owner_commands.cmd_functionality, "show or save the functionality field of a project")
    fn.add_argument("functionality_action", nargs="?", choices=("show", "set"), default="show")
    fn.add_argument("bundle_id", nargs="?")
    fn.add_argument("--file")
    ap_ = add("api", owner_commands.cmd_api, "run the general bot API on 127.0.0.1")
    ap_.add_argument("api_action", nargs="?", choices=("serve", "status"), default="serve")
    ap_.add_argument("--port", type=int)
    ap_.add_argument("--restart", action="store_true", help="restart the sub APIs of held applications")
    asp = add("appstore-prepare", owner_commands.cmd_appstore_prepare,
              "prepare a fleet build for the App Store, never submit it for review", mock=True)
    asp.add_argument("bundle_id")
    asp.add_argument("build")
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
        with assignments.identity(assignments.env_identity()):
            return int(args.func(args) or 0)
    except ThreskorError as exc:
        print("Error: %s" % exc, file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:
        print("Stopped.", file=sys.stderr)
        return 130
