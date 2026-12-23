"""List of provider adapter modules and isolated loading.

Each module is imported on its own inside a guard. If one module fails to
import or has no valid adapter, it is recorded as unavailable and the others
are still loaded. The default provider is always present, even if its own
module fails, because a built in fallback adapter takes its place.
"""

from .adapter_api import PRIORITY_DEFAULT, BotProviderAdapter

DEFAULT_PROVIDER = "grokbot"

ADAPTER_MODULES = (
    ("grokbot_adapter", "GrokBotAdapter"),
    ("claude_adapter", "ClaudeAdapter"),
    ("openai_adapter", "OpenAIAdapter"),
    ("gemini_adapter", "GeminiAdapter"),
)


class _FallbackGrokBotAdapter(BotProviderAdapter):
    provider_id = DEFAULT_PROVIDER
    priority = PRIORITY_DEFAULT
    aliases = ("grok",)


def _import_adapter_module(module_name: str):
    """Import one adapter module by name. Each import is separate, so a broken
    module raises only for itself. A new provider module added to the list is
    imported here without any other change."""
    import sys
    from . import adapter_api  # noqa: F401  keeps the package loaded
    submodule = __import__(__package__ + "." + module_name, fromlist=[module_name])
    return submodule


def load_adapters(modules=None) -> tuple:
    """Return (adapters, problems). Never raises because of one module."""
    modules = ADAPTER_MODULES if modules is None else tuple(modules)
    adapters = []
    problems = []
    seen = set()
    for entry in modules:
        module_name = entry[0] if isinstance(entry, tuple) else str(entry)
        class_name = entry[1] if isinstance(entry, tuple) and len(entry) > 1 else None
        try:
            module = _import_adapter_module(module_name)
            if class_name:
                cls = getattr(module, class_name)
            else:
                found = [
                    v for v in vars(module).values()
                    if isinstance(v, type) and issubclass(v, BotProviderAdapter) and v is not BotProviderAdapter
                    and v.__module__ == module.__name__
                ]
                if len(found) != 1:
                    raise ValueError("the module must define exactly one adapter")
                cls = found[0]
            adapter = cls()
            pid = str(adapter.provider_id).strip().lower()
            if not pid:
                raise ValueError("the adapter has no provider id")
            if pid in seen:
                raise ValueError("the provider id is already registered")
            if pid != DEFAULT_PROVIDER and int(adapter.priority) <= PRIORITY_DEFAULT:
                adapter.priority = PRIORITY_DEFAULT + 1
            seen.add(pid)
            adapters.append(adapter)
        except BaseException as exc:  # isolation: one broken module never stops the rest
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            problems.append("%s: %s" % (module_name, exc.__class__.__name__))
    if DEFAULT_PROVIDER not in seen:
        adapters.append(_FallbackGrokBotAdapter())
        problems.append("default provider module unavailable, built in fallback in use")
    return adapters, problems
