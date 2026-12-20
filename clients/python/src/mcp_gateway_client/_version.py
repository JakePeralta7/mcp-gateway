"""The single source of the package version.

``pyproject.toml`` is the only place a version literal lives; this module reads
the installed distribution metadata instead of duplicating it.
"""

import importlib.metadata

__version__ = importlib.metadata.version("mcp-gateway-client")
