"""v2.7.0a2 — alwaysLoad meta hint + T2-vocabulary tests.

Pins the LOAD-BEARING fix of v2.7.0a2: every startup tool carries the
Anthropic-namespaced ``anthropic/alwaysLoad`` hint in its MCP descriptor's
``_meta`` field so Claude Code's per-turn ToolSearch is bypassed. The T2
empirical falsification (rka_query did not surface for "what's blocked /
what needs my attention / render the research map") is the exact failure
mode this hint prevents.

Since Core 3.1 (ADR 0019) the only tools on tools/list are the startup
tools; every other handler is internal to the typed dispatch. These tests
guard:

1. Every tool on tools/list has ``_meta == {"anthropic/alwaysLoad": True}``,
   and the hint survives wire-protocol serialization (the ``_meta`` alias).
2. The registry's ``startup`` flag matches tools/list membership exactly.
3. rka_query's description carries the T2 falsification vocabulary
   ("blocked", "research map", "checkpoints", "maintenance") so the
   tool survives ToolSearch ranking even on older clients that don't
   honor alwaysLoad.

Removed with the v2.7.0a2 verb tools: the ``rka_record_literature``
signature checks (Decisions 2 and 3). The dispatcher behaviour behind
them is covered in test_v270_verb_dispatch.py.
"""

from __future__ import annotations

import asyncio

import rka.mcp.server as _live_server
from rka.mcp.server import rka_query


def _list_mcp_tools_via_async_handler() -> list:
    """Drive the public async ``mcp.list_tools()`` handler that emits the
    wire-protocol tool descriptors. This is the path a real tools/list
    request takes through FastMCP."""
    return asyncio.run(_live_server.mcp.list_tools())


def test_every_listed_tool_carries_always_load_on_the_wire() -> None:
    """Wire-protocol contract: the ``_meta`` field with leading underscore
    (per the MCP spec — pydantic field alias) must be present on every
    startup tool's serialized descriptor, with ``anthropic/alwaysLoad``
    set to True.

    If the hint were in the python ``Tool.meta`` attribute but not in the
    serialized descriptor (e.g. because of a missing by_alias=True),
    Claude Code wouldn't see it on the wire and the pin would be broken.
    """
    descriptors = _list_mcp_tools_via_async_handler()
    assert descriptors, "mcp.list_tools() returned empty — server broken?"
    for d in descriptors:
        wire = d.model_dump(by_alias=True, exclude_none=True)
        assert "_meta" in wire, f"tool {d.name!r} wire descriptor missing `_meta` field"
        assert wire["_meta"].get("anthropic/alwaysLoad") is True, (
            f"tool {d.name!r} wire-serialized _meta missing or wrong: {wire['_meta']!r}"
        )


def test_registry_startup_flag_matches_tools_list() -> None:
    """Only handlers marked ``startup`` reach FastMCP; everything else in
    the registry is an internal handler of the typed dispatch."""
    listed = {d.name for d in _list_mcp_tools_via_async_handler()}
    startup = {n for n, r in _live_server._TOOL_REGISTRY.items() if r["startup"]}
    assert listed == startup


def test_rka_query_description_contains_t2_trigger_phrases() -> None:
    """Empirical T2 failure (2026-06-02): rka_query did NOT surface for
    the PI prompt "what's blocked, what needs my attention, render the
    research map." None of those phrases were in the verb's description,
    so ToolSearch ranked the legacy ``rka_get_*`` tools higher (they
    won on NAME match).

    v2.7.0a2 adds the T2 vocabulary to the description so the tool
    survives ToolSearch ranking on older clients that don't honor
    alwaysLoad.
    """
    desc = (rka_query.__doc__ or "").lower()
    required_phrases = (
        "blocked",
        "research map",
        "checkpoints",
        "maintenance",
    )
    missing = [p for p in required_phrases if p not in desc]
    assert not missing, (
        f"rka_query description missing T2-falsification vocabulary: "
        f"{missing}. Add these phrases to the docstring's 'Trigger "
        f"phrases:' line."
    )
