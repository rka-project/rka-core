"""Real stdio discovery, with no live backend or mutable research data."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def test_cold_client_reads_skills_from_the_startup_surface(tmp_path):
    root = Path(__file__).resolve().parents[2]
    env = {
        **os.environ,
        "PYTHONPATH": str(root),
        "PYTHONDONTWRITEBYTECODE": "1",
        "RKA_API_URL": "http://127.0.0.1:9",  # no production API, even on failure
        "RKA_DATA_DIR": str(tmp_path / "unused-data"),
        "RKA_SKILL_TOOLS": "0",
    }
    params = StdioServerParameters(
        command=sys.executable,
        args=["-c", "from rka.mcp.server import mcp; mcp.run(transport='stdio')"],
        cwd=str(tmp_path),
        env=env,
    )
    with (tmp_path / "mcp.stderr").open("w", encoding="utf-8") as err:
        async with (
            stdio_client(params, errlog=err) as (read, write),
            ClientSession(read, write, read_timeout_seconds=20.0) as session,
        ):
            initialized = await session.initialize()
            # The tool list is fixed for the life of the server since Core 3.1
            # (ADR 0019), so the server does not advertise list_changed.
            assert not initialized.capabilities.tools.list_changed
            listed = {tool.name: tool for tool in (await session.list_tools()).tools}
            original = {"rka_query", "rka_execute", "rka_describe"}
            added = {"rka_list_skills", "rka_read_skill"}
            assert set(listed) == original | added
            for name in added:
                assert listed[name].annotations.read_only_hint is True
                assert listed[name].annotations.destructive_hint is False
                assert listed[name].annotations.open_world_hint is False
            # Neither a new write tool nor the project-hook helper is advertised.
            assert "rka_start_session" not in listed
            assert "rka_add_note" not in listed
            assert listed["rka_execute"].annotations is None

            inventory = await session.call_tool("rka_list_skills", {})
            assert not inventory.is_error
            value = json.loads(inventory.content[0].text)
            assert {s["name"] for s in value["skills"]} == {
                "brain",
                "executor",
                "pi",
                "mcp-credentials",
            }
            for name, reference in [
                ("executor", None),
                ("brain", "templates/stop-pivot-note.md"),
                ("brain", "templates/gap-note.md"),
            ]:
                args = {"name": name}
                if reference:
                    args["reference"] = reference
                result = await session.call_tool("rka_read_skill", args)
                assert not result.is_error
                expected = root / "rka/skills" / name / (reference or "SKILL.md")
                assert result.content[0].text.endswith(expected.read_text(encoding="utf-8"))

            # An old caller of the removed navigator gets a tool error, not a
            # silent success.
            for removed in ("rka_load_tools", "rka_help"):
                stale = await session.call_tool(removed, {"names": sorted(added)})
                assert stale.is_error, removed
                assert [block.text for block in stale.content] == [f"Unknown tool: {removed}"]
    assert not (tmp_path / "unused-data").exists()
