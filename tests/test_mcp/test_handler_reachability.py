"""Every handler in ``_TOOL_REGISTRY`` is a startup tool or reached by a typed operation.

Core 3.1 (ADR 0019) removed per-operation tool loading. A handler that no
typed operation dispatches to is dead code that only looks like a feature,
so this test makes such a handler fail the build instead of accumulating.

Technique: replace every registry handler with a recorder, stub the REST
client, and dispatch every published example of every operation in
``OPERATIONS_SCHEMA`` through the typed dispatch, using the full unions so
compatibility operations count too. Nothing contacts a backend or the
network: the recorders replace the handlers that would.
"""

from __future__ import annotations

import inspect
import json

import pytest
from pydantic import TypeAdapter

import rka.mcp.server as server
from rka.mcp import verb_dispatch
from rka.mcp.operation_args import ExecuteArgsUnion, QueryArgsUnion
from rka.mcp.operations_schema import OPERATIONS_SCHEMA
from tests.test_mcp.shared_patch import patch_shared

_QUERY = TypeAdapter(QueryArgsUnion)
_EXECUTE = TypeAdapter(ExecuteArgsUnion)


class _Response:
    status_code = 200
    is_success = True
    text = "{}"

    def json(self):
        return {}


class _Client:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def _any(self, *args, **kwargs):
        return _Response()

    get = post = put = patch = delete = _any


@pytest.fixture
def reached(monkeypatch) -> dict[str, set[str]]:
    """handler name -> operations whose examples dispatched to it."""
    seen: dict[str, set[str]] = {}
    current: list[str] = [""]

    for name, record in server._TOOL_REGISTRY.items():

        def recorder(_name=name):
            async def record(*args, **kwargs):
                seen.setdefault(_name, set()).add(current[0])
                return json.dumps({"ok": True, "id": "x"})

            return record

        monkeypatch.setitem(record, "fn", recorder())
    patch_shared(monkeypatch, "_client", lambda *a, **k: _Client())

    async def run() -> None:
        for operation, entry in OPERATIONS_SCHEMA.items():
            for example in entry.get("examples") or []:
                current[0] = operation
                call = dict(example["call"])
                if entry["tool"] == "rka_query":
                    await verb_dispatch.dispatch_query_typed(_QUERY.validate_python(call))
                else:
                    await verb_dispatch.dispatch_execute_typed(_EXECUTE.validate_python(call))

    return seen, run


async def test_every_handler_is_startup_or_reached_by_a_typed_operation(reached) -> None:
    seen, run = reached
    await run()
    startup = {name for name, record in server._TOOL_REGISTRY.items() if record["startup"]}
    # rka_start_session is the optional RKA_SKILL_TOOLS helper: a startup tool
    # when that flag is set, and never dispatched.
    optional_startup = {"rka_start_session"}
    unreached = set(server._TOOL_REGISTRY) - set(seen) - startup - optional_startup
    assert unreached == set(), (
        f"handlers no typed operation reaches: {sorted(unreached)}. Add a typed "
        "operation for each, or delete it."
    )


async def test_every_operation_reaches_at_least_one_handler(reached) -> None:
    seen, run = reached
    await run()
    covered = set().union(*seen.values())
    # These two answer from the dispatcher itself (REST probe, manifest).
    answered_in_dispatch = {"capabilities", "health"}
    assert set(OPERATIONS_SCHEMA) - covered == answered_in_dispatch


def test_the_literature_searches_are_reached() -> None:
    """The two handlers that lost their MCP path in 3.1 have typed operations."""
    for handler in ("rka_search_semantic_scholar", "rka_search_arxiv"):
        assert handler in server._TOOL_REGISTRY
        assert f'_legacy("{handler}")' in inspect.getsource(verb_dispatch.dispatch_execute)
