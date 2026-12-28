"""WebClone MCP (Model Context Protocol) Server.

Official MCP server exposing WebClone's website cloning capabilities
to AI agents and frameworks like Claude, CrewAI, etc.
"""

import asyncio

from webclone.mcp.server import main as _serve


def main() -> None:
    """Run the MCP server over stdio (console-script entry point)."""
    asyncio.run(_serve())


__all__ = ["main"]
