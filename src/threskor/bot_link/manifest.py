"""Reads which provider left a package, from local files only.

Order of sources:
  1. The field "provider" in package.json inside the package.
  2. The field "provider" in bot.json inside the package.
  3. The folder name, when it starts with a known provider id followed by a dot,
     for example grokbot.mybuild.
  4. Nothing found: the default provider, Grok Bot.

A manifest that cannot be read is ignored, so packages that worked before keep
working. A provider value that is not text is reported as a problem for that
package only.
"""

import json
import os

MANIFEST_FILES = ("package.json", "bot.json")


class ManifestProblem(Exception):
    pass


def _read_json(path: str):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError) as exc:
        raise ManifestProblem("%s cannot be read as JSON" % os.path.basename(path)) from exc


def declared_provider(folder: str, folder_name: str, known_ids) -> tuple:
    """Return (provider name or None, source)."""
    for name in MANIFEST_FILES:
        path = os.path.join(folder, name)
        if not os.path.isfile(path):
            continue
        try:
            data = _read_json(path)
        except ManifestProblem:
            # An unreadable notes file that names no provider keeps the old behavior.
            continue
        if not isinstance(data, dict) or "provider" not in data:
            continue
        value = data["provider"]
        if value is None:
            continue
        if not isinstance(value, str):
            raise ManifestProblem("the provider field in %s must be text" % name)
        value = value.strip().lower()
        if value:
            return value, name
    lowered = folder_name.lower()
    for pid in known_ids:
        if lowered.startswith(pid + "."):
            return pid, "folder name"
    return None, "default"
