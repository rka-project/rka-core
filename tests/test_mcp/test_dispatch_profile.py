"""Issue #178: the default dispatch surface is Core-only and stays within budget."""

from __future__ import annotations

import json
from typing import get_args

import pytest
from mcp import types
from pydantic import TypeAdapter, ValidationError

import rka.mcp.server as server
from rka.contracts import CORE
from rka.mcp.dispatch_profile import active_union, compat_operations_enabled, hidden_operations
from rka.mcp.operation_args import ExecuteArgsUnion, QueryArgsUnion
from rka.mcp.operations_schema import OPERATIONS_SCHEMA, operation_contract_disposition

# Compact JSON bytes of tools/list for the seven startup tools. Raise the
# ceiling only with a measured reason; every byte here is paid at the start of
# every session.
#
#   239,060  before the default profile hid non-Core operations (#178)
#   144,789  after it
#   149,372  + execution provenance fields on mission and report (#219)
#   152,600  + record_execution_audit / execution_audits (#220)
#   153,396  + portfolio_overview (#221)
#   154,893  + claim_verification_pack (#222)
#
# 160,000 is the ceiling. A change that needs more should remove something
# first.
STARTUP_SCHEMA_BUDGET_BYTES = 160_000

# These tests describe the default profile. The flag is read when the server
# module is imported, so a shell that exports it cannot be corrected here.
pytestmark = pytest.mark.skipif(
    compat_operations_enabled(),
    reason="RKA_COMPAT_OPERATIONS=1 is set; the default dispatch profile is not active",
)

NON_CORE = sorted(op for op in OPERATIONS_SCHEMA if operation_contract_disposition(op) != CORE)


def compact(value) -> int:
    return len(json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode())


async def startup_tools() -> dict[str, dict]:
    listed = await server.mcp.list_tools()
    startup = {
        "rka_query",
        "rka_execute",
        "rka_describe",
        "rka_load_tools",
        "rka_help",
        "rka_list_skills",
        "rka_read_skill",
    }
    return {
        tool.name: tool.model_dump(mode="json", by_alias=True, exclude_none=True)
        for tool in listed
        if tool.name in startup
    }


def advertised(tool: dict) -> set[str]:
    return {
        definition["properties"]["operation"]["const"]
        for definition in tool["inputSchema"]["$defs"].values()
        if "const" in definition.get("properties", {}).get("operation", {})
    }


async def test_startup_schema_stays_within_budget():
    tools = await startup_tools()
    assert len(tools) == 7
    assert compact(list(tools.values())) <= STARTUP_SCHEMA_BUDGET_BYTES


async def test_default_profile_advertises_exactly_the_core_operations():
    tools = await startup_tools()
    for name in ("rka_query", "rka_execute"):
        expected = {
            op
            for op, entry in OPERATIONS_SCHEMA.items()
            if entry["tool"] == name and operation_contract_disposition(op) == CORE
        }
        # Nested patch-operation models also carry an ``operation`` const.
        assert advertised(tools[name]) & set(OPERATIONS_SCHEMA) == expected


def test_there_are_non_core_operations_to_hide():
    assert len(NON_CORE) == 49
    assert hidden_operations(QueryArgsUnion) | hidden_operations(ExecuteArgsUnion) == set(NON_CORE)


@pytest.mark.parametrize("union", [QueryArgsUnion, ExecuteArgsUnion])
def test_compat_profile_is_the_unchanged_full_union(union):
    assert active_union(union, compat=True) is union
    full = set(get_args(get_args(union)[0]))
    kept = set(get_args(get_args(active_union(union, compat=False))[0]))
    assert kept < full
    assert {m.model_fields["operation"].default for m in full - kept} == hidden_operations(union)


@pytest.mark.parametrize("operation", ["create_manuscript", "brain_notifications_clear"])
def test_hidden_operation_is_rejected_with_the_way_back(operation):
    adapter = TypeAdapter(active_union(ExecuteArgsUnion, compat=False))
    with pytest.raises(ValidationError) as failure:
        adapter.validate_python({"operation": operation, "project_id": "prj_x"})
    message = str(failure.value)
    assert "RKA_COMPAT_OPERATIONS=1" in message and operation in message
    assert "does not match any of the expected tags" not in message


async def test_hidden_operation_call_is_a_short_tool_error():
    request = types.CallToolRequest(
        params=types.CallToolRequestParams(
            name="rka_execute",
            arguments={
                "args": {
                    "operation": "create_manuscript",
                    "project_id": "prj_x",
                    "title": "synthetic",
                }
            },
        )
    )
    result = (await server.mcp._mcp_server.request_handlers[types.CallToolRequest](request)).root
    text = "\n".join(block.text for block in result.content)
    assert result.isError
    assert "frozen Writer compatibility operation" in text
    assert "RKA_COMPAT_OPERATIONS=1" in text
    assert len(text) < 700


async def test_core_operation_still_validates_in_the_default_profile():
    adapter = TypeAdapter(active_union(ExecuteArgsUnion, compat=False))
    parsed = adapter.validate_python(
        {
            "operation": "resolve_contradiction",
            "project_id": "prj_x",
            "cluster_id": "ecl_x",
            "resolution": "synthetic",
        }
    )
    assert parsed.operation == "resolve_contradiction"
    with pytest.raises(ValidationError):
        adapter.validate_python(
            {
                "operation": "review_cluster",
                "project_id": "prj_x",
                "cluster_id": "ecl_x",
                "confidence": "confirmed",
                "synthesis": "synthetic",
            }
        )


async def test_generated_titles_are_not_advertised_but_title_properties_are():
    tools = await startup_tools()

    def string_titles(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "title" and isinstance(value, str):
                    yield value
                yield from string_titles(value)
        elif isinstance(node, list):
            for item in node:
                yield from string_titles(item)

    assert list(string_titles([tool["inputSchema"] for tool in tools.values()])) == []
    literature = tools["rka_execute"]["inputSchema"]["$defs"]["RecordLiteratureArgs"]
    assert {"type": "string"} in literature["properties"]["title"]["anyOf"]
    assert literature["properties"]["title"]["description"].startswith("Paper title")


def test_describe_tells_a_caller_why_an_operation_is_not_callable():
    from rka.mcp.operations_schema import dispatch_describe
    import asyncio

    payload = json.loads(asyncio.run(dispatch_describe("create_manuscript")))
    assert "RKA_COMPAT_OPERATIONS=1" in payload["default_profile"]
    assert "default_profile" not in json.loads(asyncio.run(dispatch_describe("record_note")))


async def test_tools_loaded_on_demand_are_compacted_too():
    name = "rka_get_status"
    was_registered = server._TOOL_REGISTRY[name]["registered"]
    await server.rka_load_tools(names=[name], ctx=server.mcp.get_context())
    try:
        schema = server.mcp._tool_manager.get_tool(name).parameters
        assert "title" not in json.dumps(schema) or all(
            not isinstance(value, str) for value in _title_values(schema)
        )
    finally:
        if not was_registered:
            server.mcp._tool_manager.remove_tool(name)
            server._TOOL_REGISTRY[name]["registered"] = False


def _title_values(node):
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "title":
                yield value
            yield from _title_values(value)
    elif isinstance(node, list):
        for item in node:
            yield from _title_values(item)


@pytest.mark.parametrize("prompt", ["brain_orientation", "executor_orientation"])
async def test_orientation_prompts_only_name_callable_operations(prompt):
    """Shipped guidance must not send an agent to an operation the profile hides."""
    import re

    rendered = await server.mcp.get_prompt(prompt, {})
    text = "\n".join(message.content.text for message in rendered.messages)
    named = set(re.findall(r'"operation":\s*"([a-z_]+)"', text))
    assert named, "the prompt is expected to show example calls"
    assert named & set(NON_CORE) == set()
    assert named <= set(OPERATIONS_SCHEMA)
