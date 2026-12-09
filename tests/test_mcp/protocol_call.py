"""Call a startup tool through the MCP protocol, in process.

The result is what a client receives for ``tools/call``: a tool error comes
back as ``is_error=True`` with the message in ``content``, not as an
exception. ``mcp.Client`` connects to the server object in memory and runs
the ``initialize`` handshake (``mode="legacy"``), the protocol era the
supported stdio clients use.
"""

from __future__ import annotations

from typing import Any

from mcp import Client, types
from mcp.server.mcpserver import MCPServer


async def call_tool(
    mcp_server: MCPServer, name: str, arguments: dict[str, Any]
) -> types.CallToolResult:
    async with Client(mcp_server, mode="legacy") as client:
        return await client.call_tool(name, arguments)
