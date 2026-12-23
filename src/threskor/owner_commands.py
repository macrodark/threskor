"""Owner commands of Threskor for bot tokens, assignments, the functionality field, the
general bot API and the preparation of a build for the App Store.

These commands are for the owner. A caller with a bot identity cannot create tokens, assign
applications or approve held packages. Tokens are shown once, at creation, and never stored.
"""

import json
import os

from . import assignments, bot_tokens, config as config_mod, project_api, project_docs, registry
from .errors import ConfigError, StateError


def _say(msg=""):
    from . import cli
    cli.say(msg)


def _owner_only(operation: str) -> None:
    ident = assignments.current_identity()
    if ident is not None:
        assignments.record_rejection(ident.get("bot", ""), "", operation, "owner_only")
        raise assignments.AssignmentRejected("not_assigned", "")


def _split(value):
    if not value:
        return []
    return [v.strip() for v in str(value).replace(",", " ").split() if v.strip()]


def cmd_tokens(args) -> int:
    action = args.tokens_action or "list"
    if action == "list":
        _owner_only("tokens list")
        rows = bot_tokens.list_tokens()
        if args.json:
            _say(json.dumps(rows, indent=2, sort_keys=True))
            return 0
        if not rows:
            _say("No bot tokens exist.")
            return 0
        for t in rows:
            _say("%s  bot %s  kind %s  state %s  apps %s  permissions %s  created %s%s" % (
                t["id"], t["bot"], t.get("kind"), t["state"], ",".join(t["apps"] or []) or "*",
                ",".join(t["permissions"] or []), t["created_at"],
                ("  expires " + t["expires_at"]) if t.get("expires_at") else ""))
        _say("Tokens: %d. Token values are never shown again." % len(rows))
        return 0
    if action == "create":
        _owner_only("tokens create")
        try:
            out = bot_tokens.create(args.bot or "", _split(args.apps), _split(args.permissions), args.expires or "")
        except bot_tokens.TokenError as exc:
            raise ConfigError(str(exc))
        if args.json:
            _say(json.dumps(out, indent=2, sort_keys=True))
            return 0
        _say("Token created for bot %s, id %s." % (out["bot"], out["id"]))
        _say("Token (shown only once, give it to the bot by a private way): %s" % out["token"])
        return 0
    if action == "revoke":
        _owner_only("tokens revoke")
        try:
            out = bot_tokens.revoke(args.token_id or "")
        except bot_tokens.TokenError as exc:
            raise ConfigError(str(exc))
        _say("Token revoked: %s (bot %s)." % (out["id"], out["bot"]))
        return 0
    raise ConfigError("Unknown tokens action.")


def cmd_assign(args) -> int:
    action = args.assign_action or "list"
    if action == "list":
        rows = assignments.list_assignments()
        ident = assignments.current_identity()
        if ident is not None:
            rows = [r for r in rows if r["state"] == "held" and r["bot"] == ident.get("bot")]
        if args.json:
            _say(json.dumps(rows, indent=2, sort_keys=True))
            return 0
        if not rows:
            _say("No assignments.")
            return 0
        for r in rows:
            _say("%s  bot %s  state %s  taken %s%s" % (r["bundle_id"], r["bot"], r["state"], r["taken_at"],
                                                    ("  released " + r["released_at"]) if r["released_at"] else ""))
        return 0
    if action == "set":
        _owner_only("assign set")
        out = assignments.owner_assign(args.bundle_id or "", args.bot or "", _split(args.permissions) or None)
        if args.json:
            _say(json.dumps(out, indent=2, sort_keys=True))
            return 0
        _say("Application %s assigned to bot %s." % (out["bundle_id"], out["bot"]))
        _say("Project token (shown only once): %s" % out["token"])
        if out.get("revoked_token_ids"):
            _say("Previous project tokens revoked: %s" % ", ".join(out["revoked_token_ids"]))
        api = out.get("project_api") or {}
        if api.get("started"):
            _say("Project sub API on 127.0.0.1:%s." % api.get("port"))
        else:
            _say("Project sub API did not start: %s" % api.get("error", "unknown"))
        return 0
    if action == "release":
        _owner_only("assign release")
        out = assignments.release(args.bundle_id or "")
        _say("Application released: %s. Its project tokens are revoked and its sub API is stopped." % out["bundle_id"])
        return 0
    if action == "rejections":
        _owner_only("assign rejections")
        rows = assignments.rejections(100)
        if args.json:
            _say(json.dumps(rows, indent=2, sort_keys=True))
            return 0
        for r in rows:
            _say("%s  bot %s  application %s  operation %s  reason %s" % (
                r.get("at"), r.get("bot") or "(unknown)", r.get("bundle_id"), r.get("operation"), r.get("reason")))
        _say("Rejections: %d" % len(rows))
        return 0
    raise ConfigError("Unknown assign action.")


def cmd_functionality(args) -> int:
    bundle = (args.bundle_id or "").strip()
    if not bundle:
        raise ConfigError("Name the application with its bundle id.")
    action = args.functionality_action or "show"
    perm = "configure" if action == "set" else ""
    with assignments.guard(bundle, perm, "functionality " + action):
        if action == "show":
            _say(json.dumps(project_docs.read(bundle), indent=2, ensure_ascii=False, sort_keys=True))
            return 0
        if action == "set":
            if not args.file:
                raise ConfigError("Give the JSON file with --file.")
            try:
                with open(os.path.expanduser(args.file), "r", encoding="utf-8") as fh:
                    doc = json.load(fh)
            except (OSError, ValueError):
                raise ConfigError("The functionality file cannot be read as JSON.")
            project_docs.write(bundle, doc)
            _say("Functionality saved for %s." % bundle)
            return 0
    raise ConfigError("Unknown functionality action.")


def cmd_api(args) -> int:
    _owner_only("api")
    from . import bot_api
    action = args.api_action or "serve"
    if action == "status":
        rows = project_api.ensure_running() if args.restart else project_api.status()
        _say(json.dumps({"general_port": bot_api.general_port(), "projects": rows}, indent=2, sort_keys=True))
        return 0
    return bot_api.serve(args.port, _say)


def prepared_path() -> str:
    return os.path.join(config_mod.home_dir(), "appstore_prepared.json")


def cmd_appstore_prepare(args) -> int:
    """Prepare a build for the App Store. This never submits the app for review.

    The build must be a stable fleet build. The preparation is recorded locally. No submission
    to App Store review exists in Threskor; that decision stays with the person who publishes.
    """
    from . import cli, filelock
    cfg = config_mod.load()
    cli.guard_license(cfg)
    with assignments.guard(args.bundle_id, "deliver", "appstore_prepare"):
        e = registry.find(args.bundle_id, args.build)
        if not e:
            raise StateError("Build %s of %s is not in the fleet registry." % (args.build, args.bundle_id))
        if e.get("state") != "fleet":
            raise StateError("Only a build released to the fleet can be prepared for the App Store. Current state: %s"
                             % e.get("state"))
        client = cli.client_for(args, cfg)
        build = client.find_build(e["app_id"], e["version"], e["build"]) if e.get("app_id") else None
        valid = bool(build) and build.get("processing") == "VALID"
        path = prepared_path()
        config_mod.ensure_home()
        with filelock.locked(path):
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                if not isinstance(data, dict):
                    data = {}
            except (OSError, ValueError):
                data = {}
            items = data.setdefault("prepared", [])
            items[:] = [i for i in items if not (isinstance(i, dict) and i.get("bundle_id") == e["bundle_id"]
                                                  and str(i.get("build")) == str(e["build"]))]
            record = {"bundle_id": e["bundle_id"], "version": e["version"], "build": e["build"],
                      "build_id": e.get("build_id", ""), "prepared_at": registry.now(),
                      "mock": bool(getattr(client, "mock", False)), "build_valid": valid,
                      "submitted_for_review": False}
            items.append(record)
            data["schema"] = 1
            filelock.write_json_atomic(path, data, mode=0o600)
        _say("Build %s of %s is prepared for the App Store%s." % (
            e["build"], e["bundle_id"], "" if valid else " (the build is not confirmed valid yet)"))
        _say("Threskor never submits an app for App Store review. That decision stays with the person who publishes.")
        _say("Threskor nunca envia una app a revision de la App Store. Esa decision es de la persona que publica.")
        return 0
