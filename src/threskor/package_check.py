"""Delivery package checks. A package is a folder prepared by a creator bot.

Expected contents:
  one .ipa file, signed for App Store distribution
  SHA256SUMS, with one line per file: the hash, two spaces, the file name
  package.json, optional, with notes from the creator bot

Nothing in this module uses the network.
"""

import hashlib
import os
import plistlib
import zipfile

from .errors import PackageError

SUMS_FILE = "SHA256SUMS"


def sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def md5_of(path: str) -> str:
    h = hashlib.md5()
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


def verify(folder: str) -> dict:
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
    return {
        "folder": folder,
        "ipa": ipa,
        "ipa_name": ipa_name,
        "ipa_sha256": sums[ipa_name],
        "ipa_size": os.path.getsize(ipa),
        "files_checked": checked,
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
