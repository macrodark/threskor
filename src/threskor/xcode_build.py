"""Local Xcode build and signing module for macOS.

Calls the Mac's own xcodebuild tool to archive a project or workspace, export a signed ipa,
assemble a standard Threskor delivery package with SHA256SUMS, and verify it before delivery.
On Linux or on a Mac without Xcode, it reports honestly that Xcode is unavailable and never
fakes success.
"""

import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import time

from . import config as config_mod
from . import filelock, package_check
from .errors import PackageError

HISTORY_SCHEMA = 1


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def history_path() -> str:
    return os.path.join(config_mod.home_dir(), "xcode_builds.json")


def _record_build(entry: dict) -> None:
    try:
        config_mod.ensure_home()
        path = history_path()
        with filelock.locked(path):
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
            else:
                data = {"schema": HISTORY_SCHEMA, "builds": []}
            if not isinstance(data, dict) or not isinstance(data.get("builds"), list):
                data = {"schema": HISTORY_SCHEMA, "builds": []}
            data["builds"].append(entry)
            data["builds"] = data["builds"][-100:]
            data["schema"] = HISTORY_SCHEMA
            filelock.write_json_atomic(path, data)
            os.chmod(path, 0o600)
    except Exception:
        pass


def recent_builds(bundle_id: str | None = None, limit: int = 20) -> list:
    path = history_path()
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        rows = data.get("builds", []) if isinstance(data, dict) else []
        if bundle_id:
            rows = [r for r in rows if r.get("bundle_id") == bundle_id]
        return list(rows[-limit:])
    except (OSError, ValueError):
        return []


def resolve_xcodebuild(xcodebuild_bin: str | None = None) -> str:
    if xcodebuild_bin:
        return xcodebuild_bin
    env_bin = os.environ.get("THRESKOR_XCODEBUILD_BIN", "").strip()
    if env_bin:
        return env_bin
    if sys.platform != "darwin":
        return ""
    return shutil.which("xcodebuild") or ""


def availability(xcodebuild_bin: str | None = None) -> dict:
    """Report whether local Xcode build tools are available on this computer."""
    binary = resolve_xcodebuild(xcodebuild_bin)
    if not binary or not os.path.isfile(binary):
        reason = (
            "Xcode build tools are available only on macOS with Xcode installed."
            if sys.platform != "darwin"
            else "xcodebuild was not found on this Mac. Install Xcode and select its command line tools."
        )
        return {"available": False, "platform": sys.platform, "xcodebuild": "", "version": "", "reason": reason}
    version_text = ""
    try:
        proc = subprocess.run([binary, "-version"], capture_output=True, text=True, timeout=15)
        if proc.returncode == 0:
            version_text = " ".join(line.strip() for line in proc.stdout.splitlines() if line.strip())[:120]
    except (OSError, subprocess.SubprocessError):
        version_text = ""
    return {
        "available": True,
        "platform": sys.platform,
        "xcodebuild": binary,
        "version": version_text,
        "reason": "",
    }


def _default_export_options(path: str, method: str = "app-store-connect", team_id: str = "") -> str:
    payload = {"method": method or "app-store-connect", "signingStyle": "automatic"}
    if team_id:
        payload["teamID"] = team_id
    with open(path, "wb") as fh:
        plistlib.dump(payload, fh)
    return path


def _find_exported_ipa(export_dir: str) -> str:
    found = []
    for root, _, files in os.walk(export_dir):
        for f in sorted(files):
            if f.lower().endswith(".ipa"):
                found.append(os.path.join(root, f))
    if not found:
        raise PackageError("xcodebuild export did not produce an .ipa file.")
    return found[0]


def build_and_package(
    project_path: str,
    scheme: str,
    output_dir: str | None = None,
    export_options_plist: str = "",
    configuration: str = "Release",
    destination: str = "generic/platform=iOS",
    team_id: str = "",
    export_method: str = "app-store-connect",
    provider: str = "xcode",
    xcodebuild_bin: str | None = None,
) -> dict:
    """Archive, export a signed ipa, assemble a delivery package and verify it.

    Returns a dictionary with package_dir and verified package info.
    Raises PackageError on any failure without affecting other applications.
    """
    avail = availability(xcodebuild_bin)
    if not avail["available"]:
        _record_build({"at": _now(), "project": project_path, "scheme": scheme, "status": "unavailable", "error": avail["reason"]})
        raise PackageError(avail["reason"])

    proj = os.path.abspath(os.path.expanduser(project_path or ""))
    if not proj or not os.path.exists(proj):
        raise PackageError("Xcode project or workspace path was not found: %s" % project_path)
    if not (scheme or "").strip():
        raise PackageError("An Xcode scheme name is required.")

    flag = "-workspace" if proj.endswith(".xcworkspace") else "-project"
    binary = avail["xcodebuild"]
    started = _now()

    with tempfile.TemporaryDirectory(prefix="threskor-xcode-") as work:
        archive_path = os.path.join(work, "App.xcarchive")
        export_dir = os.path.join(work, "export")
        os.makedirs(export_dir, exist_ok=True)
        plist_path = (
            os.path.abspath(os.path.expanduser(export_options_plist))
            if export_options_plist
            else _default_export_options(os.path.join(work, "ExportOptions.plist"), method=export_method, team_id=team_id)
        )
        if not os.path.isfile(plist_path):
            raise PackageError("Export options plist file was not found: %s" % plist_path)

        archive_cmd = [
            binary,
            "archive",
            flag,
            proj,
            "-scheme",
            scheme.strip(),
            "-configuration",
            configuration or "Release",
            "-archivePath",
            archive_path,
            "-destination",
            destination or "generic/platform=iOS",
        ]
        try:
            proc1 = subprocess.run(archive_cmd, capture_output=True, text=True, timeout=1800)
        except (OSError, subprocess.SubprocessError) as exc:
            _record_build({"at": started, "project": proj, "scheme": scheme, "status": "failed", "error": str(exc)[:240]})
            raise PackageError("Could not start xcodebuild archive: %s" % exc)
        if proc1.returncode != 0:
            err_tail = ((proc1.stderr or "") + "\n" + (proc1.stdout or "")).strip()[-300:]
            _record_build({"at": started, "project": proj, "scheme": scheme, "status": "failed", "error": err_tail})
            raise PackageError("xcodebuild archive failed with exit code %d. %s" % (proc1.returncode, err_tail))

        export_cmd = [
            binary,
            "-exportArchive",
            "-archivePath",
            archive_path,
            "-exportPath",
            export_dir,
            "-exportOptionsPlist",
            plist_path,
        ]
        try:
            proc2 = subprocess.run(export_cmd, capture_output=True, text=True, timeout=600)
        except (OSError, subprocess.SubprocessError) as exc:
            _record_build({"at": started, "project": proj, "scheme": scheme, "status": "failed", "error": str(exc)[:240]})
            raise PackageError("Could not start xcodebuild exportArchive: %s" % exc)
        if proc2.returncode != 0:
            err_tail = ((proc2.stderr or "") + "\n" + (proc2.stdout or "")).strip()[-300:]
            _record_build({"at": started, "project": proj, "scheme": scheme, "status": "failed", "error": err_tail})
            raise PackageError("xcodebuild exportArchive failed with exit code %d. %s" % (proc2.returncode, err_tail))

        ipa_src = _find_exported_ipa(export_dir)
        pkg_dir = os.path.abspath(os.path.expanduser(output_dir)) if output_dir else os.path.join(
            config_mod.home_dir(), "builds", "%s_%d" % (scheme.strip().replace(" ", "_"), int(time.time()))
        )
        os.makedirs(pkg_dir, mode=0o700, exist_ok=True)
        ipa_dest = os.path.join(pkg_dir, os.path.basename(ipa_src))
        shutil.copy2(ipa_src, ipa_dest)
        with open(os.path.join(pkg_dir, "package.json"), "w", encoding="utf-8") as fh:
            json.dump({"provider": provider or "xcode", "scheme": scheme.strip()}, fh, indent=2)
        package_check.write_sums(pkg_dir)

        info = package_check.verify(pkg_dir)
        _record_build({
            "at": started,
            "project": proj,
            "scheme": scheme.strip(),
            "bundle_id": info["bundle_id"],
            "version": info["version"],
            "build": info["build"],
            "package_dir": pkg_dir,
            "status": "verified",
            "error": "",
        })
        return {"package_dir": pkg_dir, "info": info}
