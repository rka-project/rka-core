"""Supported transport boundary for the local-first Core release.

This is not remote authorization. REST remains a trusted-local API; it must
not be exposed to untrusted clients. Re-enabling a network MCP transport needs
an independently reviewed execution policy, not just a token or hidden tools.
"""

from mcp.server.mcpserver import MCPServer


REMOTE_DISABLED = (
    "Remote MCP is disabled in RKA Core 3.0.0 pending authorization and "
    "isolation acceptance. Use 'rka mcp' over local stdio with Codex or "
    "Claude Code; keep the REST API on host loopback. "
    "See docs/REMOTE_ACCESS.md."
)


class LocalOnlyMCPServer(MCPServer):
    """Keep STDIO unchanged; also reject direct ASGI and async HTTP entry points.

    ``MCPServer.run(transport="sse" | "streamable-http")`` dispatches to the
    async runners below, so overriding them also closes ``run()``.
    """

    def sse_app(self, **kwargs):
        raise RuntimeError(REMOTE_DISABLED)

    def streamable_http_app(self, **kwargs):
        raise RuntimeError(REMOTE_DISABLED)

    async def run_sse_async(self, **kwargs) -> None:
        raise RuntimeError(REMOTE_DISABLED)

    async def run_streamable_http_async(self, **kwargs) -> None:
        raise RuntimeError(REMOTE_DISABLED)


# The SDK 1.x class was FastMCP; the stable name is kept for importers.
LocalOnlyFastMCP = LocalOnlyMCPServer
