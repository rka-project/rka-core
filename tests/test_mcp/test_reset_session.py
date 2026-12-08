"""``reset_session`` clears the one session object every module shares.

The handlers live in ``rka/mcp/handlers/`` and the tool wrapper in
``rka/mcp/core.py``. Each binds ``_session`` by import, so a reset that
rebound the name in one module would leave the counter, the entity log and
the session_start markers of the others untouched.
"""

from __future__ import annotations

import copy
import importlib
import pkgutil

import pytest

import rka.mcp.handlers as handlers_pkg
from rka.mcp import core, server


def _session_holders():
    modules = [core, server]
    for info in pkgutil.iter_modules(handlers_pkg.__path__):
        modules.append(importlib.import_module(f"{handlers_pkg.__name__}.{info.name}"))
    return [m for m in modules if "_session" in vars(m)]


@pytest.mark.asyncio
async def test_reset_clears_the_state_every_module_reads():
    session = core._session
    saved = copy.deepcopy(vars(session))
    try:
        session.tool_calls = 41
        session.entities_created.append({"type": "note", "id": "jrn_x"})
        session.decisions_made.append("dec_x")
        session.checkpoints_raised.append("chk_x")
        session.session_start_fired_for.add("prj_x")
        session.stray_attribute = "dropped by a reset"

        result = await server.rka_reset_session()

        assert "reset" in result.lower()
        holders = _session_holders()
        assert core in holders and server in holders and len(holders) > 2
        for module in holders:
            assert module._session is session, module.__name__
        assert session.tool_calls == 0
        assert session.entities_created == []
        assert session.decisions_made == []
        assert session.checkpoints_raised == []
        assert session.session_start_fired_for == set()
        assert not hasattr(session, "stray_attribute")
        assert core._tick() is session and session.tool_calls == 1
    finally:
        vars(session).clear()
        vars(session).update(saved)
