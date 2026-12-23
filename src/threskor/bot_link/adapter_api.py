"""Contract that every local bot provider adapter follows.

An adapter only recognizes which provider left a delivery package in the local inbox.
It never calls a provider, never opens a network connection and never changes the package.
The delivery itself stays in the existing inbox flow.
"""

PRIORITY_DEFAULT = 0
PRIORITY_OTHER = 100


class AdapterRejected(Exception):
    """The adapter refuses the package. Only that package fails."""


class BotProviderAdapter:
    """Base class for a local provider adapter.

    To add a provider, write a subclass with a unique provider id, a priority
    and the accepted aliases, put it in its own module, and add that module
    name to the list in providers.py. No other module needs to change.
    """

    provider_id = ""
    priority = PRIORITY_OTHER
    aliases = ()

    def accepts_name(self, name: str) -> bool:
        return name in (self.provider_id,) + tuple(self.aliases)

    def prepare(self, folder: str) -> dict:
        """Check the package folder locally and return a small description.

        The default does nothing beyond naming the provider. An adapter may
        raise AdapterRejected, or any other exception, and only its own
        package is affected.
        """
        return {"provider": self.provider_id}
