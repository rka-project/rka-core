"""Issue #179: text the agent reads must stay true as the surface changes.

Covers the look-alike operation pairs, counts written into prose, and
references to tools that are no longer where the text says they are.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

import rka.mcp.server as server
from rka.mcp.operations_schema import OPERATIONS_SCHEMA

REPO = Path(__file__).resolve().parents[2]

# Each operation's summary must name its look-alike, so an agent that reads
# one summary learns the other exists and which side it is on.
LOOK_ALIKES = [
    ("workspace_scan", "scan_workspace"),
    ("scan_workspace", "workspace_scan"),
    ("bootstrap_review", "bootstrap_workspace"),
    ("bootstrap_workspace", "bootstrap_review"),
    ("journal", "record_note"),
    ("journal", "update_note"),
    ("record_note", "journal"),
    ("update_note", "journal"),
    ("supersede_decision", "link_supersession"),
    ("link_supersession", "supersede_decision"),
]


@pytest.mark.parametrize(("operation", "counterpart"), LOOK_ALIKES)
def test_look_alike_summary_names_its_counterpart(operation: str, counterpart: str) -> None:
    summary = OPERATIONS_SCHEMA[operation]["summary"]
    assert f"`{counterpart}`" in summary, summary


def test_scan_summaries_do_not_claim_a_stored_scan() -> None:
    # Both operations reach the same handler and the manifest is ephemeral.
    for operation in ("workspace_scan", "scan_workspace"):
        summary = OPERATIONS_SCHEMA[operation]["summary"]
        assert not re.search(r"\b(writes?|stores?|records?|persists?)\s+(a\s+)?`*scn", summary)
        assert re.search(r"(writes nothing|nothing is stored)", summary), summary


async def test_query_scan_passes_its_top_level_options_to_the_handler(monkeypatch) -> None:
    """The typed model declares these top-level; they used to be dropped."""
    from rka.mcp import verb_dispatch
    from rka.mcp.operation_args import QueryWorkspaceScanArgs

    seen: dict = {}

    async def handler(**kwargs):
        seen.update(kwargs)
        return "{}"

    monkeypatch.setattr(verb_dispatch, "_legacy", lambda name: handler)
    await verb_dispatch.dispatch_query_typed(
        QueryWorkspaceScanArgs(
            project_id="prj_x",
            filters={"folder_path": "/data/ws"},
            ignore_patterns=["*.log"],
            max_file_size_mb=5,
            use_llm=False,
        )
    )
    assert seen["folder_path"] == "/data/ws"
    assert seen["ignore_patterns"] == ["*.log"]
    assert seen["max_file_size_mb"] == 5 and seen["use_llm"] is False


async def _startup_text() -> dict[str, str]:
    """Everything sent on connect: instructions, tool descriptions and schemas,
    and the bodies of the orientation prompts."""
    texts = {"RKA_INSTRUCTIONS": server.RKA_INSTRUCTIONS}
    for tool in await server.mcp.list_tools():
        texts[tool.name] = tool.description or ""
        texts[f"{tool.name}.input_schema"] = json.dumps(tool.input_schema)
    for prompt in await server.mcp.list_prompts():
        if prompt.arguments:
            continue
        rendered = await server.mcp.get_prompt(prompt.name)
        texts[f"prompt:{prompt.name}"] = "\n".join(
            getattr(message.content, "text", "") for message in rendered.messages
        )
    return texts


# A count of operations or tokens written into prose goes stale with the next
# operation added. Tool counts are excluded: the startup tool test pins those.
_PROSE_COUNT = re.compile(
    r"<\s*\d+\s*tokens?"
    r"|\b\d+[\s-]+(?:[a-zA-Z/]+\s+){0,2}(?:tokens?|operations?|ops|branches)\b"
    r"|\b\d+k\s+tokens?\b"
)


@pytest.mark.parametrize(
    "text",
    [
        "<250 tokens",
        "250 tokens",
        "89 operations",
        "81 typed operations",
        "164 total operations",
        "89 ops",
        "250-token",
        "about 1k tokens",
        "all 83 write/lifecycle operations",
    ],
)
def test_prose_count_pattern_catches_the_forms_it_guards(text: str) -> None:
    assert _PROSE_COUNT.search(text), text


async def test_startup_text_carries_no_operation_or_token_counts() -> None:
    for name, text in (await _startup_text()).items():
        found = _PROSE_COUNT.findall(text)
        assert not found, f"{name}: hard-coded count {found!r}"


async def test_startup_text_names_only_tools_that_exist() -> None:
    texts = await _startup_text()
    # Only tools a client can call: internal handlers are not on tools/list.
    known = {tool.name for tool in await server.mcp.list_tools()}
    for name, text in texts.items():
        # Prompts and schemas also carry rka_-prefixed words that are not tool
        # names (tags, field values), so only instructions and descriptions.
        if name.startswith("prompt:") or name.endswith(".input_schema"):
            continue
        for mentioned in set(re.findall(r"\brka_[a-z_]+\b", text)):
            assert mentioned in known, f"{name} mentions unknown tool {mentioned}"


# Removed in Core 3.1 (ADR 0019). Text that still points at them strands an
# agent on a tool that does not exist.
REMOVED_SURFACE = (
    "rka_load_tools",
    "rka_help",
    "rka_list_tools",
    "RKA_LEGACY_TOOLS",
    "rka_record_note",
    "rka_record_decision",
    "rka_record_literature",
    "rka_mission",
    "rka_checkpoint",
    "rka_review",
    "rka_session",
    "rka_ask",
    # Handlers no typed operation reached; deleted with the surface.
    "rka_export",
    "rka_generate_claude_md",
    "rka_set_project",
)


def _mentions(text: str, name: str) -> bool:
    return re.search(rf"\b{re.escape(name)}\b", text) is not None


async def test_startup_text_does_not_point_at_the_removed_surface() -> None:
    for name, text in (await _startup_text()).items():
        for removed in REMOVED_SURFACE:
            assert not _mentions(text, removed), f"{name} mentions removed {removed}"


def test_skills_and_commands_do_not_point_at_the_removed_surface() -> None:
    offenders = []
    for root in ("rka/skills", "plugin/skills", "plugin/commands"):
        for path in sorted((REPO / root).rglob("*.md")):
            text = path.read_text()
            for removed in REMOVED_SURFACE:
                if _mentions(text, removed):
                    offenders.append((str(path.relative_to(REPO)), removed))
    assert offenders == []
