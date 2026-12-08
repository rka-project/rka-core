"""Helpers for asserting that an MCP handler failed as a tool error (#183)."""

from __future__ import annotations

import asyncio
import json

import pytest
from mcp.server.mcpserver.exceptions import ToolError


async def tool_error_body(awaitable) -> dict:
    """Await a handler call that must fail; return the JSON body of the error."""
    with pytest.raises(ToolError) as raised:
        await awaitable
    return json.loads(str(raised.value))


def tool_error_body_sync(coroutine) -> dict:
    with pytest.raises(ToolError) as raised:
        asyncio.run(coroutine)
    return json.loads(str(raised.value))
