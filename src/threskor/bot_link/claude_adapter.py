"""Local extension point for packages left by Claude based bots. No network call."""

from .adapter_api import BotProviderAdapter


class ClaudeAdapter(BotProviderAdapter):
    provider_id = "claude"
