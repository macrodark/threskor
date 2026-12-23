"""Delivery package checks. A package is a folder prepared by a creator bot.

Expected contents:
  one .ipa file, signed for App Store distribution
  SHA256SUMS, with one line per file: the hash, two spaces, the file name
  package.json, optional, with notes from the creator bot

Code signature verification uses the macOS codesign system tool when running on macOS.
Outside macOS, codesign is not available, so verification reports the signature as not verified
rather than claiming the package is signed.

Nothing in this module uses the network.
"""

import hashlib
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import zipfile

from .errors import PackageError

SUMS_FILE = "SHA256SUMS"


def sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def find_ipa(folder: str) -> str:
    if not os.path.isdir(folder):
        raise PackageError("The package folder was not found: %s" % folder)
    ipas = sorted(f for f in os.listdir(folder) if f.lower().endswith(".ipa") and os.path.isfile(os.path.join(folder, f)))
    if not ipas:
        raise PackageError("The package folder has no .ipa file.")
    if len(ipas) > 1:
        raise PackageError("The package folder has more than one .ipa file. Keep only the build to deliver.")
    return os.path.join(folder, ipas[0])


def read_sums(folder: str) -> dict:
    path = os.path.join(folder, SUMS_FILE)
    if not os.path.isfile(path):
        raise PackageError("The package has no SHA256SUMS file.")
    sums = {}
    with open(path, "r", encoding="utf-8") as fh:
        for number, line in enumerate(fh, 1):
            line = line.rstrip("\n")
            if not line.strip():
                continue
            parts = line.split(None, 1)
            if len(parts) != 2 or len(parts[0]) != 64:
                raise PackageError("SHA256SUMS line %d is not valid." % number)
            name = parts[1].lstrip("*").strip()
            if name.startswith("./"):
                name = name[2:]
            sums[name] = parts[0].lower()
    if not sums:
        raise PackageError("SHA256SUMS is empty.")
    return sums


def read_ipa_info(ipa_path: str) -> dict:
    try:
        with zipfile.ZipFile(ipa_path) as zf:
            names = [
                n for n in zf.namelist()
                if n.startswith("Payload/") and n.endswith(".app/Info.plist") and n.count("/") == 2
            ]
            if not names:
                raise PackageError("The .ipa file has no app Info.plist inside Payload.")
            info = plistlib.loads(zf.read(names[0]))
    except zipfile.BadZipFile:
        raise PackageError("The .ipa file is not a valid archive.")
    return {
        "bundle_id": str(info.get("CFBundleIdentifier", "")),
        "version": str(info.get("CFBundleShortVersionString", "")),
        "build": str(info.get("CFBundleVersion", "")),
    }


def find_codesign() -> str | None:
    for candidate in ("/usr/bin/codesign", shutil.which("codesign")):
        if candidate and os.path.exists(candidate):
            return candidate
    return None


def _safe_extract_payload(zf: zipfile.ZipFile, dest_dir: str) -> str:
    dest_abs = os.path.abspath(dest_dir)
    app_dirs = sorted({
        n.split("/", 2)[0] + "/" + n.split("/", 2)[1]
        for n in zf.namelist()
        if n.startswith("Payload/") and len(n.split("/")) >= 2 and n.split("/")[1].endswith(".app")
    })
    if not app_dirs:
        raise PackageError("The .ipa file has no .app bundle inside Payload.")
    target_prefix = app_dirs[0] + "/"
    for member in zf.infolist():
        name = member.filename
        if name != app_dirs[0] and not name.startswith(target_prefix):
            continue
        out_path = os.path.abspath(os.path.join(dest_abs, name))
        if not (out_path == dest_abs or out_path.startswith(dest_abs + os.sep)):
            raise PackageError("The .ipa archive contains an unsafe path.")
        if member.is_dir():
            os.makedirs(out_path, exist_ok=True)
            continue
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        with zf.open(member, "r") as src, open(out_path, "wb") as dst:
            shutil.copyfileobj(src, dst)
        perm = (member.external_attr >> 16) & 0o777
        if perm:
            os.chmod(out_path, perm)
    return os.path.join(dest_abs, app_dirs[0])


def check_code_signature(ipa_path: str) -> dict:
    """Verify the Apple code signature of the .app inside an .ipa on macOS.

    Isolated behind a clear result structure: on non macOS systems it returns
    checked=False and valid=None and never claims the archive is signed.
    """
    if sys.platform != "darwin":
        return {
            "checked": False,
            "valid": None,
            "status": "unverified_non_macos",
            "detail": "Apple code signature was not checked because codesign is available only on macOS.",
        }
    codesign = find_codesign()
    if not codesign:
        return {
            "checked": False,
            "valid": False,
            "status": "codesign_missing",
            "detail": "codesign was not found on macOS; cannot verify the Apple code signature.",
        }
    try:
        with tempfile.TemporaryDirectory(prefix="threskor-codesign-") as tmp_dir:
            with zipfile.ZipFile(ipa_path) as zf:
                app_dir = _safe_extract_payload(zf, tmp_dir)
            res = subprocess.run(
                [codesign, "--verify", "--deep", "--strict", app_dir],
                capture_output=True,
                text=True,
                check=False,
            )
            if res.returncode == 0:
                return {
                    "checked": True,
                    "valid": True,
                    "status": "valid",
                    "detail": "Apple code signature verified with codesign.",
                }
            err = (res.stderr or res.stdout or "").strip().splitlines()
            summary = err[0] if err else "codesign returned exit code %d" % res.returncode
            return {
                "checked": True,
                "valid": False,
                "status": "invalid",
                "detail": summary[:300],
            }
    except PackageError:
        raise
    except Exception as exc:
        return {
            "checked": True,
            "valid": False,
            "status": "error",
            "detail": "Code signature verification failed: %s" % exc.__class__.__name__,
        }


def verify(folder: str, check_signature: bool = True) -> dict:
    folder = os.path.abspath(os.path.expanduser(folder))
    ipa = find_ipa(folder)
    sums = read_sums(folder)
    ipa_name = os.path.basename(ipa)
    if ipa_name not in sums:
        raise PackageError("SHA256SUMS does not list the .ipa file.")
    checked = []
    problems = []
    for name, expected in sorted(sums.items()):
        target = os.path.normpath(os.path.join(folder, name))
        if not target.startswith(folder + os.sep):
            problems.append("%s points outside the package" % name)
            continue
        if not os.path.isfile(target):
            problems.append("%s is listed but missing" % name)
            continue
        actual = sha256_of(target)
        if actual != expected:
            problems.append("%s does not match its SHA256 sum" % name)
        else:
            checked.append(name)
    if problems:
        raise PackageError("Package verification failed: " + "; ".join(problems))
    info = read_ipa_info(ipa)
    for field in ("bundle_id", "version", "build"):
        if not info[field]:
            raise PackageError("The app Info.plist has no %s." % field)
    if check_signature:
        sig = check_code_signature(ipa)
        if sys.platform == "darwin" and sig.get("valid") is not True:
            raise PackageError("Apple code signature verification failed: %s" % sig.get("detail", "invalid signature"))
    else:
        sig = {
            "checked": False,
            "valid": None,
            "status": "skipped",
            "detail": "Code signature check was explicitly disabled by the caller.",
        }
    return {
        "folder": folder,
        "ipa": ipa,
        "ipa_name": ipa_name,
        "ipa_sha256": sums[ipa_name],
        "ipa_size": os.path.getsize(ipa),
        "files_checked": checked,
        "code_signature": sig,
        **info,
    }


def write_sums(folder: str) -> str:
    """Helper for creator bots: write SHA256SUMS for every file in the folder except itself."""
    lines = []
    for name in sorted(os.listdir(folder)):
        path = os.path.join(folder, name)
        if name == SUMS_FILE or not os.path.isfile(path):
            continue
        lines.append("%s  %s" % (sha256_of(path), name))
    out = os.path.join(folder, SUMS_FILE)
    with open(out, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    return out
