"""Protected bearer-token injection.

The token is held as a :class:`pydantic.SecretStr` and written only into the
``Authorization`` header. It never appears in a URL, repr, log, error message or
recorded request repr, and this plugin's repr deliberately shows nothing about
it.
"""

from __future__ import annotations

from pydantic import SecretStr

from ...errors import ConfigurationError
from ..base import Plugin, PluginSlot, RequestContext

__all__ = ["AuthPlugin"]


class AuthPlugin(Plugin):
    """Inject ``Authorization: Bearer <token>`` exactly once per request."""

    id = "auth"
    slot = PluginSlot.AUTH
    protected = True

    def __init__(self, token: SecretStr) -> None:
        if not isinstance(token, SecretStr):
            raise ConfigurationError("the bearer token must be a pydantic SecretStr")
        self._token = token

    def before_request(self, ctx: RequestContext) -> None:
        ctx.headers.set("Authorization", f"Bearer {self._token.get_secret_value()}")

    def __repr__(self) -> str:
        return f"{type(self).__name__}(id={self.id!r}, token=SecretStr('**********'))"
