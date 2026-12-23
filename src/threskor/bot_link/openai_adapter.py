"""Local extension point for packages left by OpenAI based bots. No network call."""

from .adapter_api import BotProviderAdapter


class OpenAIAdapter(BotProviderAdapter):
    provider_id = "openai"
    aliases = ("codex",)
