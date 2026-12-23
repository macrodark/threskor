"""Local bot connection layer of Threskor.

Creator bots leave a delivery package in the local inbox and run one command.
This layer recognizes which provider left each package, gives Grok Bot the
fixed default place and the first priority, and hands every package to the
existing inbox flow. It works only on this computer. It calls no provider,
sends nothing to any server and collects no data.

Isolation: every adapter is loaded and called inside its own guard. A failure
in one adapter marks only the packages of that adapter, and the other
packages and the core continue.
"""

import os

from .adapter_api import PRIORITY_DEFAULT, AdapterRejected, BotProviderAdapter
from .manifest import ManifestProblem, declared_provider
from .providers import DEFAULT_PROVIDER, load_adapters

UNKNOWN_PRIORITY = 1000
FAILED_PRIORITY = 1001

__all__ = ["BotLink", "plan_inbox", "BotProviderAdapter", "AdapterRejected", "DEFAULT_PROVIDER"]


class BotLink:
    def __init__(self, modules=None):
        self.adapters, self.problems = load_adapters(modules)
        self.by_id = {}
        self.aliases = {}
        for a in self.adapters:
            pid = str(a.provider_id).strip().lower()
            self.by_id[pid] = a
            self.aliases[pid] = pid
            for alias in tuple(getattr(a, "aliases", ()) or ()):
                self.aliases.setdefault(str(alias).strip().lower(), pid)

    def resolve(self, name):
        if name is None:
            return DEFAULT_PROVIDER
        return self.aliases.get(name)

    def classify(self, inbox: str, folder_name: str) -> dict:
        """Describe one package. Never raises, except on interrupt."""
        folder = os.path.join(inbox, folder_name)
        item = {"name": folder_name, "provider": DEFAULT_PROVIDER, "ok": True, "reason": "",
                "priority": PRIORITY_DEFAULT, "source": "default"}
        try:
            known = sorted(self.aliases, key=len, reverse=True)
            declared, source = declared_provider(folder, folder_name, known)
            item["source"] = source
            pid = self.resolve(declared)
            if pid is None:
                item.update(ok=False, provider=declared, priority=UNKNOWN_PRIORITY,
                            reason="unknown bot provider %r" % declared)
                return item
            item["provider"] = pid
            adapter = self.by_id[pid]
            item["priority"] = PRIORITY_DEFAULT if pid == DEFAULT_PROVIDER else int(adapter.priority)
            adapter.prepare(folder)
        except ManifestProblem as exc:
            item.update(ok=False, priority=FAILED_PRIORITY, reason=str(exc))
        except BaseException as exc:
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            item.update(ok=False, priority=FAILED_PRIORITY,
                        reason="the %s adapter failed: %s" % (item["provider"], exc.__class__.__name__))
        return item

    def plan(self, inbox: str, names) -> list:
        """Return the packages in processing order: Grok Bot first, then others, then failures.

        Inside the same priority the current alphabetical order is kept.
        """
        items = [self.classify(inbox, n) for n in names]
        return sorted(items, key=lambda it: (it["priority"], it["name"]))


def plan_inbox(inbox: str, names) -> list:
    """Entry point for the inbox command. If this layer fails as a whole, the
    caller keeps the current alphabetical order, so existing behavior is kept."""
    return BotLink().plan(inbox, names)
