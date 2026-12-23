"""Command line interface of Threskor."""

import argparse
import getpass
import os
import shutil
import sys
import time

from . import __version__, config as config_mod, jwt_es256, license_gate, package_check, registry
from .apple import AppleClient
from .errors import LicenseBlocked, StateError, ThreskorError
from .mock_apple import MockAppleClient

PRIVACY = (
    "Privacy: Threskor keeps one hundred percent of your data on your computer and collects zero data. "
    "It contacts only App Store Connect, and only when you run a command that uses the network."
)


def say(msg: str = "") -> None:
    print(msg)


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
    path = config_mod.save(cfg)
    say("Configuration saved: %s" % path)
    say("The API key itself stays in the file you named. Threskor does not copy it.")
    return 0


def cmd_doctor(args) -> int:
    cfg = config_mod.load()
    problems = 0
    say("Threskor %s" % __version__)
    say("Python %s" % sys.version.split()[0])
    try:
        say("openssl: %s" % jwt_es256.find_openssl())
    except ThreskorError as exc:
        problems += 1
        say("openssl: missing (%s)" % exc)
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
            say("API key file: present and readable, format looks valid")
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
    return 0


def _resolve_app(client, cfg, info) -> str:
    if cfg.get("app_id"):
        return cfg["app_id"]
    return client.find_app(info["bundle_id"])["id"]


def cmd_groups(args) -> int:
    cfg = config_mod.load()
    guard_license(cfg)
    client = client_for(args, cfg)
    app_id = cfg.get("app_id") or client.find_app(args.bundle_id or "")["id"]
    for g in client.list_groups(app_id):
        kind = "internal" if g["internal"] else "external"
        auto = "automatic distribution" if g["auto"] else "manual distribution"
        say("%s (%s, %s)" % (g["name"], kind, auto))
    return 0


def cmd_deliver(args) -> int:
    cfg = config_mod.load()
    guard_license(cfg)
    info = package_check.verify(args.package)
    say("Package verified: %s version %s build %s" % (info["bundle_id"], info["version"], info["build"]))
    existing = registry.find(info["bundle_id"], info["build"])
    if existing and existing.get("state") not in ("failed",):
        raise StateError("Build %s is already in the fleet registry with state %s." % (info["build"], existing.get("state")))
    client = client_for(args, cfg)
    app_id = _resolve_app(client, cfg, info)
    canary = client.group_by_name(app_id, cfg["canary_group"])
    upload_id = client.upload_build(app_id, info["ipa"], info["version"], info["build"], cfg["platform"])
    say("Upload accepted by %s." % ("the local mock backend" if client.mock else "App Store Connect"))
    entry = {
        "bundle_id": info["bundle_id"],
        "version": info["version"],
        "build": info["build"],
        "ipa_sha256": info["ipa_sha256"],
        "app_id": app_id,
        "upload_id": upload_id,
        "state": "uploaded",
        "mock": bool(client.mock),
    }
    if existing:
        registry.update(info["bundle_id"], info["build"], "uploaded", upload_id=upload_id)
    else:
        registry.add(entry)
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
        if build and build.get("processing") in ("VALID", ""):
            break
        time.sleep(poll)
    if not build:
        registry.update(info["bundle_id"], info["build"], "processing")
        say("The build is uploaded but not visible yet. Run threskor canary later.")
        return 0
    registry.update(info["bundle_id"], info["build"], "processed", build_id=build["id"])
    client.add_build_to_group(canary["id"], build["id"])
    registry.update(info["bundle_id"], info["build"], "canary", note="assigned to canary group")
    say("Build %s is in quarantine in the internal canary group %s." % (info["build"], cfg["canary_group"]))
    say("Next: install it on the canary device, run the smoke test, then run threskor smoke with pass or fail.")
    return 0


def inbox_dir() -> str:
    return os.path.join(config_mod.home_dir(), "inbox")


def cmd_inbox(args) -> int:
    """Process every delivery package that a bot left in the local inbox, one after another.

    Each package is handled on its own. If one package fails, the failure is recorded and moved
    aside, and the other packages are still processed.
    """
    cfg = config_mod.load()
    guard_license(cfg)
    inbox = inbox_dir()
    done = os.path.join(config_mod.home_dir(), "done")
    failed = os.path.join(config_mod.home_dir(), "failed")
    for d in (inbox, done, failed):
        os.makedirs(d, mode=0o700, exist_ok=True)
    names = sorted(
        n for n in os.listdir(inbox)
        if os.path.isdir(os.path.join(inbox, n)) and not n.startswith(".") and not n.endswith(".partial")
    )
    if not names:
        say("The inbox is empty: %s" % inbox)
        return 0
    failures = 0
    for n in names:
        src = os.path.join(inbox, n)
        say("Inbox package: %s" % n)
        try:
            cmd_deliver(argparse.Namespace(package=src, mock=args.mock))
            shutil.move(src, os.path.join(done, n))
        except ThreskorError as exc:
            failures += 1
            say("Package %s failed: %s" % (n, exc))
            target = os.path.join(failed, n)
            if os.path.exists(target):
                target = target + "." + str(int(time.time()))
            shutil.move(src, target)
    say("Inbox processed: %d package(s), %d failed." % (len(names), failures))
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
    client = client_for(args, cfg)
    build = client.find_build(e["app_id"], e["version"], e["build"])
    if not build:
        raise StateError("The build is not processed yet.")
    group = client.group_by_name(e["app_id"], cfg["canary_group"])
    client.add_build_to_group(group["id"], build["id"])
    registry.update(e["bundle_id"], e["build"], "canary", build_id=build["id"])
    say("Build %s is in the canary group %s." % (e["build"], cfg["canary_group"]))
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
    if e.get("state") != "canary_passed":
        raise StateError("Only a build that passed the canary smoke test can go to the fleet. Current state: %s" % e.get("state"))
    client = client_for(args, cfg)
    fleet = client.group_by_name(e["app_id"], cfg["fleet_group"])
    client.add_build_to_group(fleet["id"], e["build_id"])
    previous = registry.last_stable_before(e["bundle_id"], e["build"])
    registry.update(e["bundle_id"], e["build"], "fleet", note="released to fleet group")
    say("Build %s is released to the internal fleet group %s." % (e["build"], cfg["fleet_group"]))
    if previous:
        say("Previous stable build in the registry: %s" % previous["build"])
    say("Threskor never submits an app for App Store review. That decision stays with the person who publishes.")
    return 0


def cmd_rollback(args) -> int:
    cfg = config_mod.load()
    guard_license(cfg)
    e = _entry(args)
    client = client_for(args, cfg)
    notes = []
    if e.get("build_id"):
        for name in (cfg["canary_group"], cfg["fleet_group"]):
            try:
                g = client.group_by_name(e["app_id"], name)
                client.remove_build_from_group(g["id"], e["build_id"])
            except ThreskorError as exc:
                notes.append("could not remove from %s: %s" % (name, exc))
        client.expire_build(e["build_id"])
        notes.append("defective build expired")
    previous = registry.last_stable_before(e["bundle_id"], e["build"])
    if previous and previous.get("build_id"):
        fleet = client.group_by_name(e["app_id"], cfg["fleet_group"])
        client.add_build_to_group(fleet["id"], previous["build_id"])
        notes.append("previous stable build %s distributed again to %s" % (previous["build"], cfg["fleet_group"]))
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
    try:
        return int(args.func(args) or 0)
    except ThreskorError as exc:
        print("Error: %s" % exc, file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:
        print("Stopped.", file=sys.stderr)
        return 130
