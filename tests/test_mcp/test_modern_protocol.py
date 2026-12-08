"""The startup tools behave the same on protocol 2026-07-28 as on the
``initialize`` era (#242).

SDK 2.x also serves the 2026-07-28 protocol (``server/discover`` and
per-request ``_meta`` envelopes), and a 2.x client in its default ``auto``
mode uses it. Each test asserts the era it negotiated, so a silent fallback
to the handshake era cannot make it pass.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from mcp import Client
from mcp.types.version import LATEST_HANDSHAKE_VERSION, MODERN_PROTOCOL_VERSIONS

import rka.mcp.server as server

ROOT = Path(__file__).resolve().parents[2]


def _texts(result) -> list[str]:
    return [block.text for block in result.content]


async def _session_view(mode: str) -> dict:
    async with Client(server.mcp, mode=mode) as client:
        tools = (await client.list_tools()).tools
        calls = {}
        for name, arguments in (
            ("rka_describe", {}),
            ("rka_describe", {"operation": "record_note"}),
            ("rka_list_skills", {}),
            ("rka_describe", {"operation": "no_such_operation"}),
            ("rka_query", {"args": {"operation": "no_such_operation"}}),
        ):
            result = await client.call_tool(name, arguments)
            calls[f"{name} {json.dumps(arguments)}"] = (result.is_error, _texts(result))
        return {
            "version": client.protocol_version,
            "tools": [(t.name, t.input_schema, t.annotations, t.meta) for t in tools],
            "calls": calls,
        }


async def test_modern_era_matches_the_handshake_era():
    modern = await _session_view("auto")
    legacy = await _session_view("legacy")

    assert modern["version"] in MODERN_PROTOCOL_VERSIONS
    assert legacy["version"] == LATEST_HANDSHAKE_VERSION

    assert modern["tools"] == legacy["tools"]
    assert [t[0] for t in modern["tools"]] == [
        "rka_query",
        "rka_describe",
        "rka_list_skills",
        "rka_read_skill",
        "rka_execute",
    ]
    assert modern["calls"] == legacy["calls"]

    describe_ok = modern["calls"]['rka_describe {"operation": "record_note"}']
    assert describe_ok[0] is False
    assert json.loads(describe_ok[1][0])["operation"] == "record_note"
    unknown = modern["calls"]['rka_describe {"operation": "no_such_operation"}']
    assert unknown[0] is True
    assert unknown[1][0].startswith("Error executing tool rka_describe: {")
    invalid = modern["calls"]['rka_query {"args": {"operation": "no_such_operation"}}']
    assert invalid[0] is True
    assert invalid[1][0].startswith("Error executing tool rka_query: 1 validation error")


# RKA_COMPAT_OPERATIONS is read when the server module is imported, so the
# compatibility profile runs in its own interpreter. The backend is a stub
# transport; warnings are errors, so a deprecation warning raised while the
# notice is sent as a log message would fail the call.
_COMPAT_PROBE = """
import asyncio, json, warnings
import httpx
from mcp import Client
import rka.mcp.server as server

def handle(request):
    return httpx.Response(200, json={"type": "object", "stub": request.url.path})

class Stub(httpx.AsyncClient):
    def __init__(self, *args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handle)
        super().__init__(*args, **kwargs)

httpx.AsyncClient = Stub
warnings.simplefilter("error")

async def run(mode):
    logs = []
    async def on_log(params):
        logs.append(params.data)
    async with Client(server.mcp, mode=mode, logging_callback=on_log) as client:
        result = await client.call_tool(
            "rka_query",
            {"args": {"operation": "semantic_patch_schema", "project_id": "prj_x"}},
        )
        return {
            "version": client.protocol_version,
            "is_error": result.is_error,
            "text": result.content[0].text,
            "logs": logs,
        }

async def main():
    print(json.dumps({mode: await run(mode) for mode in ("auto", "legacy")}))

asyncio.run(main())
"""


def test_deprecated_compat_operation_carries_its_notice_on_both_eras(tmp_path):
    env = {
        **os.environ,
        "RKA_COMPAT_OPERATIONS": "1",
        "RKA_API_URL": "http://127.0.0.1:9",
        "RKA_DATA_DIR": str(tmp_path / "data"),
        "PYTHONPATH": str(ROOT),
    }
    env.pop("RKA_SKILL_TOOLS", None)
    done = subprocess.run(
        [sys.executable, "-c", _COMPAT_PROBE],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    results = json.loads(done.stdout.strip().splitlines()[-1])
    assert results["auto"]["version"] in MODERN_PROTOCOL_VERSIONS
    assert results["legacy"]["version"] == LATEST_HANDSHAKE_VERSION
    for mode, result in results.items():
        assert result["is_error"] is False, (mode, result["text"])
        body = json.loads(result["text"])
        assert body["stub"] == "/api/semantic-patches/schema"
        (notice,) = body["notices"]
        assert notice["event"] == "rka.compatibility.deprecated_operation"
        assert notice["operation"] == "semantic_patch_schema"
    # The log message is best effort: delivered on the handshake era, while
    # a 2026-07-28 connection has no channel for it.
    (logged,) = results["legacy"]["logs"]
    assert json.loads(logged)["operation"] == "semantic_patch_schema"
    assert results["auto"]["logs"] == []
    assert "MCPDeprecationWarning" not in done.stderr
