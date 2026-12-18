"""Compatibility shim: env scrubbing now lives in mcp_gateway.env_scrub.

Re-exported for one release; migrate importers and then delete this module.
"""

from mcp_gateway.env_scrub import scrub_gateway_env as scrub_gateway_env
