"""The USER_MANUAL table of removed tool names matches what the code dispatches."""

from __future__ import annotations

from pathlib import Path

import rka.mcp.server as server
from tests.test_mcp.removed_tool_map import (
    END,
    FLAG_ONLY,
    NO_OPERATION,
    START,
    reached_operations,
    render,
)

MANUAL = Path(__file__).resolve().parents[2] / "docs" / "USER_MANUAL.md"


async def test_manual_table_is_the_generated_one() -> None:
    text = MANUAL.read_text()
    current = text[text.index(START) : text.index(END) + len(END)]
    expected = render(await reached_operations())
    assert current == expected, (
        "docs/USER_MANUAL.md removed-tool table is stale; regenerate it with "
        "tests/test_mcp/removed_tool_map.render()"
    )


def test_tools_without_an_operation_are_really_gone() -> None:
    for name in NO_OPERATION:
        assert name not in server._TOOL_REGISTRY, name


async def test_flag_only_tools_are_registered_but_not_reachable_by_default() -> None:
    published = {tool.name for tool in await server.mcp.list_tools()}
    reached = await reached_operations()
    for name in FLAG_ONLY:
        assert name in server._TOOL_REGISTRY, name
        assert name not in reached, f"{name} is reached by a typed operation"
        assert server._TOOL_REGISTRY[name]["startup"] is server._SKILL_TOOLS_ALWAYS_ON, name
        assert (name in published) is server._SKILL_TOOLS_ALWAYS_ON, name
