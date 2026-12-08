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
        texts[f"{tool.name}.inputSchema"] = json.dumps(tool.inputSchema)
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
    known = set(server._TOOL_REGISTRY)
    for name, text in texts.items():
        # Prompts and schemas also carry rka_-prefixed words that are not tool
        # names (tags, field values), so only instructions and descriptions.
        if name.startswith("prompt:") or name.endswith(".inputSchema"):
            continue
        for mentioned in set(re.findall(r"\brka_[a-z_]+\b", text)):
            assert mentioned in known, f"{name} mentions unknown tool {mentioned}"


async def test_startup_tools_do_not_point_at_a_demoted_browser() -> None:
    texts = await _startup_text()
    for demoted in server._DEMOTED_NAVIGATORS:
        for name, text in texts.items():
            assert demoted not in text, f"{name} points at deferred tool {demoted}"


async def test_help_and_describe_are_described_by_what_they_document() -> None:
    texts = await _startup_text()
    assert "legacy TOOL" in texts["RKA_INSTRUCTIONS"]
    # Nowhere on connect, and in no packaged skill, is rka_help called an alias
    # of rka_describe: they document different things.
    alias = re.compile(r"alias\s+(?:of|for)\s+`?rka_describe", re.IGNORECASE)
    for name, text in texts.items():
        assert not alias.search(text) or "Not an alias" in text, name
    for root in ("rka/skills", "plugin/skills"):
        for path in sorted((REPO / root).rglob("*.md")):
            for line in path.read_text().splitlines():
                if alias.search(line):
                    assert "Not an alias" in line, f"{path}: {line}"
    assert "rka_help" in {tool.name for tool in await server.mcp.list_tools()}


def test_skills_do_not_load_a_tool_that_is_already_on() -> None:
    always_on = {
        name
        for name, record in server._TOOL_REGISTRY.items()
        if record["tier"] == server._TIER_ALWAYS_ON and name not in server._DEMOTED_NAVIGATORS
    }
    assert "rka_read_skill" in always_on
    offenders = []
    for root in ("rka/skills", "plugin/skills"):
        for path in sorted((REPO / root).rglob("*.md")):
            for call in re.findall(
                r"rka_load_tools\(\s*(?:names\s*=\s*)?\[([^\]]*)\]", path.read_text()
            ):
                loaded = set(re.findall(r"rka_[a-z_]+", call))
                if loaded & always_on:
                    offenders.append((str(path.relative_to(REPO)), sorted(loaded & always_on)))
    assert offenders == []
