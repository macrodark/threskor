"""Mock backend for test mode. It never opens a network connection.

State is kept in a JSON file inside the local Threskor folder, so a test can run several commands
in a row. Processing finishes after a configurable number of status checks.
"""

import json
import os

from . import config as config_mod
from . import filelock
from .errors import AppleError


class MockAppleClient:
    mock = True

    def __init__(self):
        self.path = os.path.join(config_mod.home_dir(), "mock_apple.json")

    def _load(self) -> dict:
        if not os.path.exists(self.path):
            return {
                "apps": {
            "com.example.demo": {"id": "MOCKAPP1", "name": "Demo"},
            "com.example.alpha": {"id": "MOCKAPP_ALPHA", "name": "Alpha"},
            "com.example.beta": {"id": "MOCKAPP_BETA", "name": "Beta"},
            "com.example.gamma": {"id": "MOCKAPP_GAMMA", "name": "Gamma"},
            "com.example.delta": {"id": "MOCKAPP_DELTA", "name": "Delta"},
        },
                "uploads": {},
                "builds": {},
                "groups": {
                    "G_CANARY": {"app": "MOCKAPP1", "name": "Canary", "internal": True, "auto": False, "builds": []},
                    "G_FLEET": {"app": "MOCKAPP1", "name": "Fleet", "internal": True, "auto": False, "builds": []},
                    "G_CANARY_ALPHA": {"app": "MOCKAPP_ALPHA", "name": "Canary", "internal": True, "auto": False, "builds": []},
                    "G_FLEET_ALPHA": {"app": "MOCKAPP_ALPHA", "name": "Fleet", "internal": True, "auto": False, "builds": []},
                    "G_CANARY_BETA": {"app": "MOCKAPP_BETA", "name": "Canary", "internal": True, "auto": False, "builds": []},
                    "G_FLEET_BETA": {"app": "MOCKAPP_BETA", "name": "Fleet", "internal": True, "auto": False, "builds": []},
                    "G_CANARY_GAMMA": {"app": "MOCKAPP_GAMMA", "name": "Canary", "internal": True, "auto": False, "builds": []},
                    "G_FLEET_GAMMA": {"app": "MOCKAPP_GAMMA", "name": "Fleet", "internal": True, "auto": False, "builds": []},
                    "G_CANARY_DELTA": {"app": "MOCKAPP_DELTA", "name": "Canary", "internal": True, "auto": False, "builds": []},
                    "G_FLEET_DELTA": {"app": "MOCKAPP_DELTA", "name": "Fleet", "internal": True, "auto": False, "builds": []},
                    "G_CANARY_BETA2": {"app": "MOCKAPP_BETA", "name": "Canary Beta", "internal": True, "auto": False, "builds": []},
                    "G_FLEET_BETA2": {"app": "MOCKAPP_BETA", "name": "Fleet Beta", "internal": True, "auto": False, "builds": []},
                },
                "checks_before_processed": 1,
            }
        with open(self.path, "r", encoding="utf-8") as fh:
            return json.load(fh)

    def _save(self, data: dict) -> None:
        config_mod.ensure_home()
        filelock.write_json_atomic(self.path, data)

    def _locked(self):
        """Serialize read, modify and write cycles of the mock state across processes and threads."""
        config_mod.ensure_home()
        return filelock.locked(self.path)

    def check_access(self) -> int:
        return len(self._load()["apps"])

    def find_app(self, bundle_id: str) -> dict:
        apps = self._load()["apps"]
        if bundle_id not in apps:
            raise AppleError("No app with bundle id %s was found in this App Store Connect account." % bundle_id)
        return dict(apps[bundle_id])

    def upload_build(self, app_id: str, ipa_path: str, version: str, build: str, platform: str) -> str:
        with self._locked():
            data = self._load()
            upload_id = "MOCKUP%d" % (len(data["uploads"]) + 1)
            data["uploads"][upload_id] = {
                "app": app_id, "version": version, "build": build, "platform": platform,
                "checks": 0, "size": os.path.getsize(ipa_path),
            }
            self._save(data)
            return upload_id

    def upload_state(self, upload_id: str) -> dict:
        with self._locked():
            data = self._load()
            up = data["uploads"].get(upload_id)
            if not up:
                raise AppleError("The mock upload was not found.")
            up["checks"] += 1
            done = up["checks"] > int(data.get("checks_before_processed", 1))
            if done:
                if up["app"] == "MOCKAPP1":
                    bid = "MOCKBUILD" + str(up["build"])
                else:
                    bid = "MOCKBUILD_%s_%s" % (up["app"], up["build"])
                data["builds"].setdefault(bid, {
                    "app": up["app"], "version": up["version"], "build": up["build"],
                    "processing": "VALID", "expired": False,
                })
            self._save(data)
            return {"state": "COMPLETE" if done else "PROCESSING", "errors": []}

    def find_build(self, app_id: str, version: str, build: str) -> dict | None:
        for bid, b in self._load()["builds"].items():
            if b["app"] == app_id and str(b["build"]) == str(build):
                if version and str(b.get("version", "")) != str(version):
                    continue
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
        with self._locked():
            data = self._load()
            g = self._group(data, group_id)
            if build_id not in g["builds"]:
                g["builds"].append(build_id)
            self._save(data)

    def remove_build_from_group(self, group_id: str, build_id: str) -> None:
        with self._locked():
            data = self._load()
            g = self._group(data, group_id)
            g["builds"] = [b for b in g["builds"] if b != build_id]
            self._save(data)

    def expire_build(self, build_id: str) -> None:
        with self._locked():
            data = self._load()
            if build_id not in data["builds"]:
                raise AppleError("Mock build not found.")
            data["builds"][build_id]["expired"] = True
            for g in data["groups"].values():
                g["builds"] = [b for b in g["builds"] if b != build_id]
            self._save(data)

    def list_testers(self, app_id: str, group_id: str | None = None) -> list:
        data = self._load()
        testers = data.get("testers", {}) if isinstance(data.get("testers"), dict) else {}
        valid_groups = {
            gid for gid, g in data.get("groups", {}).items()
            if g.get("app") == app_id and (group_id is None or gid == group_id)
        }
        out = []
        for tid, t in testers.items():
            tgroups = t.get("groups", [])
            if group_id is not None:
                if group_id not in tgroups:
                    continue
            elif valid_groups and tgroups and not any(gid in valid_groups for gid in tgroups):
                continue
            out.append({
                "id": tid,
                "email": t.get("email", ""),
                "first_name": t.get("first_name", ""),
                "last_name": t.get("last_name", ""),
                "groups": [data["groups"][gid]["name"] for gid in tgroups if gid in data["groups"]],
            })
        return sorted(out, key=lambda x: x["email"])

    def add_tester(self, email: str, first_name: str = "", last_name: str = "", group_id: str | None = None) -> dict:
        with self._locked():
            data = self._load()
            testers = data.setdefault("testers", {})
            if group_id:
                self._group(data, group_id)
            existing_id = None
            for tid, t in testers.items():
                if (t.get("email") or "").lower() == email.lower():
                    existing_id = tid
                    break
            if existing_id is None:
                existing_id = "MOCKTESTER%d" % (len(testers) + 1)
                testers[existing_id] = {
                    "email": email.lower(),
                    "first_name": first_name or "",
                    "last_name": last_name or "",
                    "groups": [],
                }
            else:
                if first_name:
                    testers[existing_id]["first_name"] = first_name
                if last_name:
                    testers[existing_id]["last_name"] = last_name
            if group_id and group_id not in testers[existing_id]["groups"]:
                testers[existing_id]["groups"].append(group_id)
            self._save(data)
            t = testers[existing_id]
            return {"id": existing_id, "email": t["email"], "first_name": t["first_name"], "last_name": t["last_name"]}

    def assign_tester_to_group(self, email: str, group_id: str) -> dict:
        with self._locked():
            data = self._load()
            self._group(data, group_id)
            testers = data.setdefault("testers", {})
            for tid, t in testers.items():
                if (t.get("email") or "").lower() == email.lower():
                    if group_id not in t.setdefault("groups", []):
                        t["groups"].append(group_id)
                    self._save(data)
                    return {"id": tid, "email": t["email"], "first_name": t.get("first_name", ""), "last_name": t.get("last_name", "")}
            raise AppleError("Tester %s was not found in the local mock backend." % email)

    def remove_tester(self, email: str, group_id: str | None = None) -> dict:
        with self._locked():
            data = self._load()
            testers = data.setdefault("testers", {})
            target_id = None
            for tid, t in testers.items():
                if (t.get("email") or "").lower() == email.lower():
                    target_id = tid
                    break
            if target_id is None:
                raise AppleError("Tester %s was not found in the local mock backend." % email)
            t = testers[target_id]
            if group_id:
                self._group(data, group_id)
                t["groups"] = [g for g in t.get("groups", []) if g != group_id]
            else:
                testers.pop(target_id, None)
            self._save(data)
            return {"id": target_id, "email": t["email"], "first_name": t.get("first_name", ""), "last_name": t.get("last_name", "")}
