"""Pydantic wire models for mcp-gateway's public API.

``_generated.py`` is produced from ``contracts/openapi-v1.json`` by
``scripts/generate_models.py``; never edit it by hand. ``resources.py``
re-exports the models the registry and typed resources reference.
"""

from ._generated import *  # noqa: F403
from .resources import *  # noqa: F403
from .resources import __all__ as _resource_models

__all__ = list(_resource_models)
