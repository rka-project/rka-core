"""Shared fixtures for RKA tests."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest
import pytest_asyncio

from rka.infra.database import Database


def _reset_mcp_session() -> None:
    """Give the process-wide MCP session object a fresh state, in place.

    ``rka.mcp.core._session`` models one MCP stdio process: it counts tool
    calls and remembers which projects have fired the session_start hook.
    Every RKA MCP module binds that same object, so it is reset in place (as
    ``rka_reset_session`` does) rather than rebound. Without this, whether a
    test sees the hook request depends on which tests ran before it in the
    same process, which differs between a single-test run, a serial run and
    each pytest-xdist worker. The module is not imported here: tests that
    never load the MCP layer pay nothing.
    """
    core = sys.modules.get("rka.mcp.core")
    if core is None:
        return
    session = core._session
    vars(session).clear()
    vars(session).update(vars(type(session)()))


@pytest.fixture(autouse=True)
def _fresh_mcp_session():
    """Each test starts, and leaves, the MCP session as a new process would."""
    _reset_mcp_session()
    yield
    _reset_mcp_session()


@pytest.fixture(scope="session")
def event_loop():
    """Create an event loop for the test session."""
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest_asyncio.fixture
async def db(tmp_path: Path):
    """Create a fresh in-memory database with schema initialized."""
    db_path = str(tmp_path / "test.db")
    database = Database(db_path)
    await database.connect()
    await database.initialize_schema()
    await database.initialize_phase2_schema()
    yield database
    await database.close()


@pytest_asyncio.fixture
async def db_with_project(db: Database):
    """Database with project_state initialized."""
    await db.execute(
        """UPDATE project_states
           SET project_name = 'Test Project',
               project_description = 'Unit test project',
               current_phase = 'phase_1',
               phases_config = '["phase_1", "phase_2", "phase_3"]'
           WHERE project_id = 'proj_default'"""
    )
    await db.execute(
        """INSERT INTO project_state (id, project_name, project_description, current_phase, phases_config)
           VALUES (1, 'Test Project', 'Unit test project', 'phase_1',
                   '["phase_1", "phase_2", "phase_3"]')"""
    )
    await db.commit()
    return db
