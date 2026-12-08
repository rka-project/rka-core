"""The session_start hook fired by ``rka.mcp.core._maybe_fire_session_start``.

Every handler call goes through the ``tool()`` wrapper, which fires the hook
for the call's ``project_id`` after the handler body. The hook fires once per
project in an MCP process: ``tests/conftest.py`` resets the process-wide
session before every test, so each test here starts as a new MCP process.

Request-capturing tests elsewhere stub the hook out; this module is where its
behaviour is pinned.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from pydantic import TypeAdapter

from rka.mcp import core
from rka.mcp.operation_args import QueryArgsUnion
from rka.mcp.verb_dispatch import dispatch_query_typed
from tests.test_mcp.shared_patch import patch_shared

HOOK_PATH = "/api/hooks/fire"


class _Backend:
    """Synthetic REST backend that records requests and can fail the hook."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.hook_failure: Exception | None = None
        self.hook_status = 200

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.requests.append({"method": request.method, "path": request.url.path, "body": body})
        if request.url.path == HOOK_PATH:
            if self.hook_failure is not None:
                raise self.hook_failure
            return httpx.Response(self.hook_status, json={"fired": True})
        return httpx.Response(200, json={"ok": True})

    def client(self, _project_id: str | None = None) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.MockTransport(self.handler),
            base_url="http://testserver",
        )

    def hook_requests(self) -> list[dict[str, Any]]:
        return [r for r in self.requests if r["path"] == HOOK_PATH]


@pytest.fixture
def backend(monkeypatch: pytest.MonkeyPatch) -> _Backend:
    fake = _Backend()
    patch_shared(monkeypatch, "_client", fake.client)
    return fake


def _expected_hook(project_id: str) -> dict[str, Any]:
    return {
        "method": "POST",
        "path": HOOK_PATH,
        "body": {
            "event": "session_start",
            "payload": {
                "project_id": project_id,
                "session_start_iso": core._session.session_start,
                "actor": "brain",
            },
        },
    }


async def _read_run(project_id: str) -> None:
    args = TypeAdapter(QueryArgsUnion).validate_python(
        {"operation": "experiment_runs", "project_id": project_id, "id": "run_01XYZ"}
    )
    await dispatch_query_typed(args)


@pytest.mark.asyncio
async def test_first_dispatched_call_fires_once_after_the_handler(
    backend: _Backend,
) -> None:
    await _read_run("prj_alpha")

    assert [(r["method"], r["path"]) for r in backend.requests] == [
        ("GET", "/api/experiment-runs/run_01XYZ"),
        ("POST", HOOK_PATH),
    ]
    assert backend.hook_requests() == [_expected_hook("prj_alpha")]
    assert core._session.session_start_fired_for == {"prj_alpha"}


@pytest.mark.asyncio
async def test_later_calls_for_the_same_project_do_not_fire(
    backend: _Backend,
) -> None:
    await _read_run("prj_alpha")
    await _read_run("prj_alpha")
    await _read_run("prj_alpha")

    assert backend.hook_requests() == [_expected_hook("prj_alpha")]
    assert [r["path"] for r in backend.requests].count("/api/experiment-runs/run_01XYZ") == 3


@pytest.mark.asyncio
async def test_a_second_project_fires_once_more(backend: _Backend) -> None:
    await _read_run("prj_alpha")
    await _read_run("prj_beta")
    await _read_run("prj_alpha")
    await _read_run("prj_beta")

    assert backend.hook_requests() == [
        _expected_hook("prj_alpha"),
        _expected_hook("prj_beta"),
    ]
    assert core._session.session_start_fired_for == {"prj_alpha", "prj_beta"}


@pytest.mark.asyncio
@pytest.mark.parametrize("project_id", [None, ""])
async def test_no_project_id_is_a_no_op(backend: _Backend, project_id) -> None:
    await core._maybe_fire_session_start(project_id)

    assert backend.requests == []
    assert core._session.session_start_fired_for == set()


@pytest.mark.asyncio
async def test_a_failed_fire_is_silent_and_re_arms_the_project(
    backend: _Backend,
) -> None:
    backend.hook_failure = httpx.ConnectError("backend down")

    # The handler result is still delivered; the hook failure does not raise.
    await _read_run("prj_alpha")
    assert backend.hook_requests() == [_expected_hook("prj_alpha")]
    assert core._session.session_start_fired_for == set()

    # The next call for the project retries the hook ...
    backend.hook_failure = None
    await _read_run("prj_alpha")
    assert backend.hook_requests() == [_expected_hook("prj_alpha")] * 2
    assert core._session.session_start_fired_for == {"prj_alpha"}

    # ... and once it has succeeded, the project is not fired again.
    await _read_run("prj_alpha")
    assert len(backend.hook_requests()) == 2


@pytest.mark.asyncio
async def test_an_error_status_counts_as_fired(backend: _Backend) -> None:
    # Only an exception re-arms. The hook does not check the status code, so
    # a 5xx answer from the backend marks the project as fired.
    backend.hook_status = 503

    await core._maybe_fire_session_start("prj_alpha")
    await core._maybe_fire_session_start("prj_alpha")

    assert backend.hook_requests() == [_expected_hook("prj_alpha")]
    assert core._session.session_start_fired_for == {"prj_alpha"}
