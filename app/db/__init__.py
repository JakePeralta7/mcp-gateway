"""Database package: the SQLAlchemy model base.

Importing this package must not build an engine or read the bootstrap
environment. Engine/session state lives in :mod:`app.db.session`
and is configured explicitly by the application lifecycle.
"""

from app.db.base import Base

__all__ = ["Base"]
