"""Client for the App Store Connect API, using the user's own API key.

Only actions needed for internal beta delivery are implemented. Threskor never submits an app for
App Store review.
"""

import os
import time
from urllib.parse import quote

from . import jwt_es256, package_check, transport
from .errors import AppleError


class AppleClient:
    mock = False

    def __init__(self, key_path: str, key_id: str, issuer_id: str):
        self.key_path = key_path
        self.key_id = key_id
        self.issuer_id = issuer_id
        self._token = ""
        self._token_time = 0.0

    def token(self) -> str:
        if not self._token or time.time() - self._token_time > 15 * 60:
            self._token = jwt_es256.make_token(self.key_path, self.key_id, self.issuer_id)
            self._token_time = time.time()
        return self._token

    def call(self, method: str, path: str, body: dict | None = None) -> dict:
        return transport.api_request(method, path, self.token(), body)

    def check_access(self) -> int:
        data = self.call("GET", "/v1/apps?limit=1")
        return len(data.get("data", []))

    def find_app(self, bundle_id: str) -> dict:
        data = self.call("GET", "/v1/apps?filter[bundleId]=%s&limit=10" % quote(bundle_id))
        for app in data.get("data", []):
            if app.get("attributes", {}).get("bundleId") == bundle_id:
                return {"id": app["id"], "name": app.get("attributes", {}).get("name", "")}
        raise AppleError("No app with bundle id %s was found in this App Store Connect account." % bundle_id)

    def upload_build(self, app_id: str, ipa_path: str, version: str, build: str, platform: str) -> str:
        created = self.call("POST", "/v1/buildUploads", {
            "data": {
                "type": "buildUploads",
                "attributes": {
                    "cfBundleShortVersionString": version,
                    "cfBundleVersion": build,
                    "platform": platform,
                },
                "relationships": {"app": {"data": {"type": "apps", "id": app_id}}},
            }
        })
        upload_id = created["data"]["id"]
        reserved = self.call("POST", "/v1/buildUploadFiles", {
            "data": {
                "type": "buildUploadFiles",
                "attributes": {
                    "assetType": "ASSET",
                    "fileName": os.path.basename(ipa_path),
                    "fileSize": os.path.getsize(ipa_path),
                    "uti": "com.apple.ipa",
                },
                "relationships": {"buildUpload": {"data": {"type": "buildUploads", "id": upload_id}}},
            }
        })
        file_id = reserved["data"]["id"]
        operations = reserved["data"].get("attributes", {}).get("uploadOperations", []) or []
        with open(ipa_path, "rb") as fh:
            for op in operations:
                fh.seek(int(op.get("offset", 0)))
                chunk = fh.read(int(op.get("length", 0)))
                transport.put_part(op["url"], op.get("method", "PUT"), op.get("requestHeaders", []), chunk)
        self.call("PATCH", "/v1/buildUploadFiles/%s" % quote(file_id), {
            "data": {
                "type": "buildUploadFiles",
                "id": file_id,
                "attributes": {
                    "uploaded": True,
                    "sourceFileChecksums": {
                        "file": {"algorithm": "SHA_256", "hash": package_check.sha256_of(ipa_path)}
                    },
                },
            }
        })
        return upload_id

    def upload_state(self, upload_id: str) -> dict:
        data = self.call("GET", "/v1/buildUploads/%s" % quote(upload_id))
        state = data.get("data", {}).get("attributes", {}).get("state", {}) or {}
        errors = [e.get("message", "") or e.get("description", "") for e in state.get("errors", []) or []]
        return {"state": state.get("state", "UNKNOWN"), "errors": errors}

    def find_build(self, app_id: str, version: str, build: str) -> dict | None:
        path = (
            "/v1/builds?filter[app]=%s&filter[version]=%s&include=preReleaseVersion&limit=20"
            % (quote(app_id), quote(build))
        )
        if version:
            path += "&filter[preReleaseVersion.version]=%s" % quote(version)
        data = self.call("GET", path)
        prv_versions = {}
        for item in data.get("included", []) or []:
            if item.get("type") == "preReleaseVersions":
                prv_versions[item.get("id")] = str(item.get("attributes", {}).get("version", ""))
        for b in data.get("data", []):
            attrs = b.get("attributes", {})
            if str(attrs.get("version")) != str(build):
                continue
            if version:
                prv_id = (
                    b.get("relationships", {})
                    .get("preReleaseVersion", {})
                    .get("data", {})
                    .get("id")
                )
                if prv_id and prv_id in prv_versions and prv_versions[prv_id] != str(version):
                    continue
            return {
                "id": b["id"],
                "processing": attrs.get("processingState", ""),
                "expired": bool(attrs.get("expired", False)),
            }
        return None

    def list_groups(self, app_id: str) -> list:
        data = self.call("GET", "/v1/apps/%s/betaGroups?limit=200" % quote(app_id))
        groups = []
        for g in data.get("data", []):
            a = g.get("attributes", {})
            groups.append({
                "id": g["id"],
                "name": a.get("name", ""),
                "internal": bool(a.get("isInternalGroup", False)),
                "auto": a.get("hasAccessToAllBuilds"),
            })
        return groups

    def group_by_name(self, app_id: str, name: str) -> dict:
        for g in self.list_groups(app_id):
            if g["name"] == name:
                return g
        raise AppleError("The TestFlight group named %s was not found. Create it in App Store Connect first." % name)

    def add_build_to_group(self, group_id: str, build_id: str) -> None:
        self.call("POST", "/v1/betaGroups/%s/relationships/builds" % quote(group_id), {
            "data": [{"type": "builds", "id": build_id}]
        })

    def remove_build_from_group(self, group_id: str, build_id: str) -> None:
        self.call("DELETE", "/v1/betaGroups/%s/relationships/builds" % quote(group_id), {
            "data": [{"type": "builds", "id": build_id}]
        })

    def expire_build(self, build_id: str) -> None:
        self.call("PATCH", "/v1/builds/%s" % quote(build_id), {
            "data": {"type": "builds", "id": build_id, "attributes": {"expired": True}}
        })

    def list_testers(self, app_id: str, group_id: str | None = None) -> list:
        if group_id:
            path = "/v1/betaGroups/%s/betaTesters?limit=200" % quote(group_id)
        else:
            path = "/v1/betaTesters?filter[apps]=%s&limit=200" % quote(app_id)
        data = self.call("GET", path)
        out = []
        for item in data.get("data", []):
            attrs = item.get("attributes", {})
            out.append({
                "id": item["id"],
                "email": attrs.get("email", ""),
                "first_name": attrs.get("firstName", "") or "",
                "last_name": attrs.get("lastName", "") or "",
            })
        return out

    def _find_tester_by_email(self, email: str) -> dict | None:
        data = self.call("GET", "/v1/betaTesters?filter[email]=%s&limit=10" % quote(email))
        for item in data.get("data", []):
            attrs = item.get("attributes", {})
            if (attrs.get("email") or "").lower() == email.lower():
                return {
                    "id": item["id"],
                    "email": attrs.get("email", ""),
                    "first_name": attrs.get("firstName", "") or "",
                    "last_name": attrs.get("lastName", "") or "",
                }
        return None

    def add_tester(self, email: str, first_name: str = "", last_name: str = "", group_id: str | None = None) -> dict:
        attrs = {"email": email}
        if first_name:
            attrs["firstName"] = first_name
        if last_name:
            attrs["lastName"] = last_name
        body: dict = {"data": {"type": "betaTesters", "attributes": attrs}}
        if group_id:
            body["data"]["relationships"] = {
                "betaGroups": {"data": [{"type": "betaGroups", "id": group_id}]}
            }
        created = self.call("POST", "/v1/betaTesters", body)
        item = created.get("data", {})
        a = item.get("attributes", {})
        return {
            "id": item.get("id", ""),
            "email": a.get("email", email),
            "first_name": a.get("firstName", first_name) or "",
            "last_name": a.get("lastName", last_name) or "",
        }

    def assign_tester_to_group(self, email: str, group_id: str) -> dict:
        tester = self._find_tester_by_email(email)
        if not tester:
            raise AppleError("Tester %s was not found in App Store Connect." % email)
        self.call("POST", "/v1/betaGroups/%s/relationships/betaTesters" % quote(group_id), {
            "data": [{"type": "betaTesters", "id": tester["id"]}]
        })
        return tester

    def remove_tester(self, email: str, group_id: str | None = None) -> dict:
        tester = self._find_tester_by_email(email)
        if not tester:
            raise AppleError("Tester %s was not found in App Store Connect." % email)
        if group_id:
            self.call("DELETE", "/v1/betaGroups/%s/relationships/betaTesters" % quote(group_id), {
                "data": [{"type": "betaTesters", "id": tester["id"]}]
            })
        else:
            self.call("DELETE", "/v1/betaTesters/%s" % quote(tester["id"]))
        return tester
