"""Local activity log. One JSON line per inbox package result, written on this computer only.

It records which bot adapter left a package, which application it belonged to, the result and
the time. It records no personal data and is never sent anywhere. A failure to write the log
never stops a delivery.
"""

import json
import os

from . import config as config_mod
from . import filelock
from . import registry

MAX_LINES = 20000


def log_path() -> str:
    return os.path.join(config_mod.home_dir(), "activity.jsonl")


def record(event: dict) -> bool:
    try:
        config_mod.ensure_home()
        path = log_path()
        line = dict(event)
        line.setdefault("at", registry.now())
        with filelock.locked(path):
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(line, sort_keys=True) + "\n")
        return True
    except Exception:
        return False


def read() -> list:
    path = log_path()
    if not os.path.exists(path):
        return []
    out = []
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh.readlines()[-MAX_LINES:]:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if isinstance(item, dict):
                    out.append(item)
    except OSError:
        return out
    return out
