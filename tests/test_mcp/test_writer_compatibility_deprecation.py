"""Runtime compatibility notices for frozen Writer MCP operations."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest

from rka.mcp.operation_args import (
    CreateManuscriptArgs,
    QueryManuscriptArgs,
    QueryStatusArgs,
)


class WarningContext:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def warning(self, message: str) -> None:
        self.calls.append(message)


@pytest.mark.asyncio
async def test_deprecated_query_warns_and_carries_the_notice(monkeypatch) -> None:
    import rka.mcp.server as mcp_server

    expected = '[{"id": "man_legacy"}]'
    dispatch = AsyncMock(return_value=expected)
    monkeypatch.setattr(mcp_server, "_dispatch_query_typed", dispatch)
    context = WarningContext()

    result = await mcp_server.rka_query(
        QueryManuscriptArgs(project_id="prj_test", id="man_legacy"),
        ctx=context,
    )

    # A JSON array is returned unchanged: wrapping it would break the frozen
    # callers that parse it. The notice still goes out as a log message.
    assert result == expected
    assert len(context.calls) == 1
    metadata = json.loads(context.calls[0])
    assert "deprecated" in metadata["message"]
    assert metadata["operation"] == "manuscript"
    assert metadata["owner"] == "rka-writer"
    assert metadata["removal_version"] == "not_scheduled"


@pytest.mark.asyncio
async def test_deprecated_write_warns_and_carries_the_notice(monkeypatch) -> None:
    import rka.mcp.server as mcp_server

    expected = '{"id": "man_new", "revision": 1}'
    dispatch = AsyncMock(return_value=expected)
    monkeypatch.setattr(mcp_server, "_dispatch_execute_typed", dispatch)
    context = WarningContext()

    result = await mcp_server.rka_execute(
        CreateManuscriptArgs(project_id="prj_test", title="Legacy manuscript"),
        ctx=context,
    )

    # A JSON object gains a notices key and keeps every other field.
    payload = json.loads(result)
    [notice] = payload.pop("notices")
    assert payload == json.loads(expected)
    assert notice["operation"] == "create_manuscript" and notice["owner"] == "rka-writer"
    assert len(context.calls) == 1
    assert json.loads(context.calls[0]) == notice


class FailingLogContext:
    """A context whose log channel fails, as the SDK's can (#242)."""

    def __init__(self, exc: Exception) -> None:
        self.exc = exc

    async def warning(self, message: str) -> None:
        raise self.exc


@pytest.mark.parametrize(
    "exc",
    [RuntimeError("log channel closed"), UserWarning("deprecated logging, as an error")],
)
async def test_a_failed_log_message_does_not_fail_the_operation(monkeypatch, exc) -> None:
    import rka.mcp.server as mcp_server

    dispatch = AsyncMock(return_value='{"id": "man_new"}')
    monkeypatch.setattr(mcp_server, "_dispatch_execute_typed", dispatch)

    result = await mcp_server.rka_execute(
        CreateManuscriptArgs(project_id="prj_test", title="Legacy manuscript"),
        ctx=FailingLogContext(exc),
    )

    # The notice in the result is the contract; the log message is best effort.
    [notice] = json.loads(result)["notices"]
    assert notice["operation"] == "create_manuscript"


@pytest.mark.asyncio
async def test_core_query_does_not_warn(monkeypatch) -> None:
    import rka.mcp.server as mcp_server

    dispatch = AsyncMock(return_value='{"phase": "execution"}')
    monkeypatch.setattr(mcp_server, "_dispatch_query_typed", dispatch)
    context = WarningContext()

    result = await mcp_server.rka_query(
        QueryStatusArgs(project_id="prj_test"),
        ctx=context,
    )

    assert context.calls == []
    assert result == '{"phase": "execution"}'  # no notice on a Core operation


async def test_context_injection_does_not_expand_public_tool_schema() -> None:
    import rka.mcp.server as mcp_server

    tools = {tool.name: tool for tool in await mcp_server.mcp.list_tools()}

    for name in ("rka_query", "rka_execute"):
        properties = tools[name].input_schema["properties"]
        assert set(properties) == {"args"}
        assert "ctx" not in properties
