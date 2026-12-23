"""Local extension point for packages left by Gemini based bots. No network call."""

from .adapter_api import BotProviderAdapter


class GeminiAdapter(BotProviderAdapter):
    provider_id = "gemini"
