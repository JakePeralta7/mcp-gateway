"""Domain modules and the write-tool registration entry point.

Importing this package registers every read tool. Write tools are registered
by :func:`register_writes`, which ``server.main`` calls only after settings
load and only when the operator disabled read-only mode and declared a
write-scope token. The package guard makes that registration happen at most
once per process.
"""

from __future__ import annotations

# Imported for their registration side effects and re-exported deliberately.
from gateway_admin_mcp.helpers import admin_workspaces as admin_workspaces
from gateway_admin_mcp.helpers import agents as agents
from gateway_admin_mcp.helpers import audit as audit
from gateway_admin_mcp.helpers import cache as cache
from gateway_admin_mcp.helpers import groups as groups
from gateway_admin_mcp.helpers import identity as identity
from gateway_admin_mcp.helpers import mcps as mcps
from gateway_admin_mcp.helpers import policies as policies
from gateway_admin_mcp.helpers import skills as skills
from gateway_admin_mcp.helpers import workspaces as workspaces

#: Domains with write tools; each exposes register_writes().
_WRITE_MODULES = (workspaces, admin_workspaces, policies)

_writes_registered = False


def register_writes() -> None:
    """Register write tools for every domain exactly once."""
    global _writes_registered
    if _writes_registered:
        return
    for module in _WRITE_MODULES:
        module.register_writes()
    _writes_registered = True


def writes_registered() -> bool:
    """Report whether write registration ran in this process."""
    return _writes_registered


__all__ = ["register_writes", "writes_registered"]
