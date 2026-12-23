"""Local adapter for Grok Bot, the fixed default and first priority provider.

A package that names no provider is treated as a Grok Bot package.
This adapter makes no network call.
"""

from .adapter_api import PRIORITY_DEFAULT, BotProviderAdapter


class GrokBotAdapter(BotProviderAdapter):
    provider_id = "grokbot"
    priority = PRIORITY_DEFAULT
    aliases = ("grok",)
