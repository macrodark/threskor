"""Mock backend for test mode. It never opens a network connection.

State is kept in a JSON file inside the local Threskor folder, so a test can run several commands
in a row. Processing finishes after a configurable number of status checks.
"""

import json
import os

from . import config as config_mod
from .errors import AppleError


class MockAppleClient:
    mock = True

    def __init__(self):
        self.path = os.path.join(config_mod.home_dir(), "mock_apple.json")

    def _load(self) -> dict:
        if not os.path.exists(self.path):
            return {
                "apps": {"com.example.demo": {"id": "MOCKAPP1", "name": "Demo"}},
                "uploads": {},
                "builds": {},
                "groups": {
                    "G_CANARY": {"app": "MOCKAPP1", "name": "Canary", "internal": True, "auto": False, "builds": []},
                    "G_FLEET": {"app": "MOCKAPP1", "name": "Fleet", "internal": True, "auto": False, "builds": []},
                },
                "checks_before_processed": 1,
            }
        with open(self.path, "r", encoding="utf-8") as fh:
            return json.load(fh)

    def _save(self, data: dict) -> None:
        config_mod.ensure_home()
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, sort_keys=True)

    def check_access(self) -> int:
        return len(self._load()["apps"])

    def find_app(self, bundle_id: str) -> dict:
        apps = self._load()["apps"]
        if bundle_id not in apps:
            raise AppleError("No app with bundle id %s was found in this App Store Connect account." % bundle_id)
        return dict(apps[bundle_id])

    def upload_build(self, app_id: str, ipa_path: str, version: str, build: str, platform: str) -> str:
        data = self._load()
        upload_id = "MOCKUP%d" % (len(data["uploads"]) + 1)
        data["uploads"][upload_id] = {
            "app": app_id, "version": version, "build": build, "platform": platform,
            "checks": 0, "size": os.path.getsize(ipa_path),
        }
        self._save(data)
        return upload_id

    def upload_state(self, upload_id: str) -> dict:
        data = self._load()
        up = data["uploads"].get(upload_id)
        if not up:
            raise AppleError("The mock upload was not found.")
        up["checks"] += 1
        done = up["checks"] > int(data.get("checks_before_processed", 1))
        if done:
            bid = "MOCKBUILD" + str(up["build"])
            data["builds"].setdefault(bid, {
                "app": up["app"], "version": up["version"], "build": up["build"],
                "processing": "VALID", "expired": False,
            })
        self._save(data)
        return {"state": "COMPLETE" if done else "PROCESSING", "errors": []}

    def find_build(self, app_id: str, version: str, build: str) -> dict | None:
        for bid, b in self._load()["builds"].items():
            if b["app"] == app_id and str(b["build"]) == str(build):
                return {"id": bid, "processing": b["processing"], "expired": b["expired"]}
        return None

    def list_groups(self, app_id: str) -> list:
        return [
            {"id": gid, "name": g["name"], "internal": g["internal"], "auto": g["auto"]}
            for gid, g in self._load()["groups"].items() if g["app"] == app_id
        ]

    def group_by_name(self, app_id: str, name: str) -> dict:
        for g in self.list_groups(app_id):
            if g["name"] == name:
                return g
        raise AppleError("The TestFlight group named %s was not found. Create it in App Store Connect first." % name)

    def _group(self, data, group_id):
        if group_id not in data["groups"]:
            raise AppleError("Mock group not found.")
        return data["groups"][group_id]

    def add_build_to_group(self, group_id: str, build_id: str) -> None:
        data = self._load()
        g = self._group(data, group_id)
        if build_id not in g["builds"]:
            g["builds"].append(build_id)
        self._save(data)

    def remove_build_from_group(self, group_id: str, build_id: str) -> None:
        data = self._load()
        g = self._group(data, group_id)
        g["builds"] = [b for b in g["builds"] if b != build_id]
        self._save(data)

    def expire_build(self, build_id: str) -> None:
        data = self._load()
        if build_id not in data["builds"]:
            raise AppleError("Mock build not found.")
        data["builds"][build_id]["expired"] = True
        for g in data["groups"].values():
            g["builds"] = [b for b in g["builds"] if b != build_id]
        self._save(data)
