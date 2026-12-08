"""Dispatch-tool description contract and handler-registry sanity.

Originally the v2.7.0 PR-1 eight-verb surface tests. The seven v2.7.0a2
verb tools were removed in Core 3.1 (ADR 0019); what remains pins the
description contract (v2.7.0 Graft C) on the three typed dispatch tools,
and that the handlers the dispatch routes to are still in the internal
registry.

- Each dispatch tool has a non-empty description used by LLM clients as
  the tool blurb.
- Each description LEADS WITH a role tag — [BRAIN], [EXECUTOR], [PI], or
  [ANY] (or a slash combination like [BRAIN/EXECUTOR/PI]).
- The lead paragraph stays within 500 characters.
"""

from __future__ import annotations

import asyncio
import re

import pytest

import rka.mcp.server as _live_server


DISPATCH_TOOLS = ("rka_query", "rka_execute", "rka_describe")


# Acceptable role-tag prefixes. Multi-role combinations like
# [BRAIN/EXECUTOR/PI] and [BRAIN][PI] are both legal — we accept any
# combination so long as the description STARTS with a bracketed role
# tag.
_ROLE_TAG_RE = re.compile(
    r"^\s*\[(?:BRAIN|EXECUTOR|PI|ANY)"
    r"(?:[/,\s\]\[BRAINEXECUTORPIANY]*)\]"
)


def _description(name: str) -> str:
    """The FastMCP-rendered description (what LLM clients see)."""
    tools = {t.name: t for t in asyncio.run(_live_server.mcp.list_tools())}
    assert name in tools, f"{name!r} is not on tools/list"
    return tools[name].description or ""


@pytest.mark.parametrize("name", DISPATCH_TOOLS)
def test_dispatch_description_non_empty(name: str) -> None:
    """Every dispatch tool has a non-empty rendered description so LLM
    clients don't see an empty blurb in the tool catalog."""
    assert _description(name).strip(), f"{name!r} has empty FastMCP description"


@pytest.mark.parametrize("name", DISPATCH_TOOLS)
def test_dispatch_description_starts_with_role_tag(name: str) -> None:
    """v2.7.0 Graft C — every dispatch description LEADS with a bracketed
    role tag: [BRAIN], [EXECUTOR], [PI], [ANY], or a multi-role
    combination such as [BRAIN/EXECUTOR/PI] or [BRAIN][PI]."""
    desc = _description(name)
    first_line = next((line.strip() for line in desc.splitlines() if line.strip()), "")
    assert _ROLE_TAG_RE.match(first_line), (
        f"{name!r} description first line {first_line[:80]!r} "
        f"does not start with a [BRAIN]/[EXECUTOR]/[PI]/[ANY] role tag "
        f"(Graft C). Full description prefix: {desc[:200]!r}"
    )
    assert desc.lstrip().startswith("["), (
        f"{name!r} description does not open with '[' — got prefix: {desc[:60]!r}"
    )


# Anthropic's MCP guidance recommends concise tool descriptions. Our
# descriptions are docstring-based and unavoidably longer because they
# include Args: blocks, but we keep the first prose paragraph (the
# part LLM clients actually pre-load) tight.
@pytest.mark.parametrize("name", DISPATCH_TOOLS)
def test_dispatch_summary_within_500_chars(name: str) -> None:
    """The summary (first paragraph of the docstring) stays within
    ~500 chars so the LLM-facing blurb is concise."""
    paragraphs = [p for p in _description(name).split("\n\n") if p.strip()]
    summary = paragraphs[0] if paragraphs else ""
    assert len(summary) <= 500, (
        f"{name!r} summary paragraph is {len(summary)} chars; "
        f"keep the lead paragraph ≤500 for LLM-client tool-catalog "
        f"economy. Summary: {summary[:120]!r}..."
    )


def test_load_bearing_handlers_remain_in_the_registry() -> None:
    """The typed dispatch looks handlers up by name in ``_TOOL_REGISTRY``;
    removing the per-tool MCP surface in 3.1 must not drop a handler."""
    for n in (
        "rka_add_note",
        "rka_add_decision",
        "rka_create_mission",
        "rka_submit_checkpoint",
        "rka_submit_report",
        "rka_link_literature_to_zotero",
        "rka_ingest_document",
    ):
        assert n in _live_server._TOOL_REGISTRY, f"handler {n!r} missing from _TOOL_REGISTRY"
