"""The USER_MANUAL table of removed tool names matches what the code dispatches."""

from __future__ import annotations

from pathlib import Path

import rka.mcp.server as server
from tests.test_mcp.removed_tool_map import END, NO_OPERATION, START, reached_operations, render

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
