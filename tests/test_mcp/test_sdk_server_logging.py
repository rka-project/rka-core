"""A failed tool call is not echoed into the server's log (#242).

SDK 2.x logs every failed tool call at INFO with its full message
(``Tool 'rka_query' failed: '<text>'``); SDK 1.x did not. On stdio that
record goes to stderr, which MCP clients keep in their log files, so an
oversized argument or backend validation detail would be copied there. Core
keeps only WARNING and above from that logger.
"""

from __future__ import annotations

import logging

import rka.mcp.server as server
from rka.mcp.core import SDK_SERVER_LOGGER
from tests.test_mcp.protocol_call import call_tool

MARKER = "rka-log-leak-marker-" + "x" * 2000


async def test_failed_tool_call_is_not_logged_below_warning(caplog):
    caplog.set_level(logging.DEBUG)

    unknown = await call_tool(server.mcp, "rka_describe", {"operation": MARKER})
    invalid = await call_tool(server.mcp, "rka_query", {"args": {"operation": MARKER}})

    assert unknown.is_error and MARKER in unknown.content[0].text
    assert invalid.is_error and MARKER in invalid.content[0].text
    leaked = [r for r in caplog.records if MARKER in r.getMessage()]
    assert leaked == []
    assert not [r for r in caplog.records if r.name == SDK_SERVER_LOGGER]


def test_sdk_server_logger_keeps_warnings():
    sdk_logger = logging.getLogger(SDK_SERVER_LOGGER)
    assert not sdk_logger.isEnabledFor(logging.INFO)
    assert sdk_logger.isEnabledFor(logging.WARNING)
