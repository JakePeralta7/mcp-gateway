"""Database package: the SQLAlchemy model base.

Importing this package must not build an engine or read the bootstrap
environment. Engine/session state lives in :mod:`mcp_gateway.db.session`
and is configured explicitly by the application lifecycle.
"""

from mcp_gateway.db.base import Base

__all__ = ["Base"]
