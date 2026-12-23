"""Resolution of the application that a command works on.

Threskor can serve several applications at the same time. Each configured application has its
own bundle id, App Store Connect app id, groups and platform. A configuration that only has the
single "app_id" keeps working exactly as before.

Rules, in order:
  1. If the bundle id is in the list of applications, that application is used.
  2. Otherwise, if the single "app_id" is set, it is used, as in the single application setup.
  3. Otherwise the app id is looked up by bundle id in App Store Connect (or the mock backend).

When several applications are configured, a package whose bundle id is not one of them, and for
which no single "app_id" exists, is refused for that package only.
"""

from . import config as config_mod
from .errors import ConfigError


def settings_for(cfg: dict, bundle_id: str | None) -> dict:
    bundle_id = (bundle_id or "").strip()
    base = {
        "bundle_id": bundle_id,
        "app_id": "",
        "name": "",
        "canary_group": cfg.get("canary_group") or config_mod.DEFAULTS["canary_group"],
        "fleet_group": cfg.get("fleet_group") or config_mod.DEFAULTS["fleet_group"],
        "platform": cfg.get("platform") or config_mod.DEFAULTS["platform"],
        "source": "single",
    }
    listed = config_mod.apps(cfg)
    if bundle_id:
        found = config_mod.find_app(cfg, bundle_id)
        if found is not None:
            out = dict(base)
            out["app_id"] = found.get("app_id", "")
            out["name"] = found.get("name", "")
            for key in ("canary_group", "fleet_group", "platform"):
                if found.get(key):
                    out[key] = found[key]
            out["source"] = "list"
            return out
    if cfg.get("app_id"):
        base["app_id"] = cfg["app_id"]
        return base
    if listed and bundle_id:
        raise ConfigError(
            "The application %s is not in the configured list of applications. "
            "Add it with: threskor apps add %s" % (bundle_id, bundle_id)
        )
    base["source"] = "lookup"
    return base


def known_bundle_ids(cfg: dict) -> list:
    return [a["bundle_id"] for a in config_mod.apps(cfg)]
