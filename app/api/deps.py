"""Request-scoped dependencies shared by the API routers.

The providers themselves live in :mod:`app.request_providers` so auth modules
can use them without importing the API package. They are re-exported here to
keep router imports and ``dependency_overrides`` keys stable.
"""

from __future__ import annotations

from app.request_providers import get_auth_runtime as get_auth_runtime
from app.request_providers import get_config_store as get_config_store
from app.request_providers import get_runtime_snapshot as get_runtime_snapshot
from app.request_providers import get_session_factory as get_session_factory
