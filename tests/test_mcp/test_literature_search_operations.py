"""search_semantic_scholar / search_arxiv: typed operations over the search handlers.

Before Core 3.1 these searches were reachable only by loading the
per-operation tools; ADR 0019 removed that path and these two typed
operations replace it. No test here contacts the network: every outbound
request goes to an in-process mock transport.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from mcp import types
from pydantic import TypeAdapter, ValidationError

import rka.mcp.server as server
from rka.mcp import verb_dispatch
from rka.mcp.operation_args import ExecuteArgsUnion
from rka.mcp.operations_schema import OPERATIONS_SCHEMA, operation_maturity

_EXECUTE = TypeAdapter(ExecuteArgsUnion)

S2_PAPERS = {
    "total": 3,
    "data": [
        {
            "title": f"Paper {n}",
            "authors": [{"name": "A. Author"}],
            "year": 2024,
            "venue": "Synthetic Venue",
            "externalIds": {"DOI": f"10.0/synthetic.{n}"},
            "url": f"https://example.org/{n}",
            "abstract": "Synthetic abstract.",
            "citationCount": n,
        }
        for n in range(3)
    ],
}

ARXIV_FEED = (
    "<feed>"
    + "".join(
        f"<entry><id>http://arxiv.org/abs/2401.0000{n}</id>"
        f"<title>Preprint {n}</title><summary>Synthetic summary.</summary>"
        f"<published>2024-01-0{n + 1}T00:00:00Z</published>"
        f"<author><name>B. Author</name></author>"
        f'<category term="cs.LG"/></entry>'
        for n in range(3)
    )
    + "</feed>"
)


# ---------------------------------------------------------------------------
# Every top-level field reaches the handler
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("call", "handler", "expected"),
    [
        (
            {
                "operation": "search_semantic_scholar",
                "project_id": "prj_x",
                "query": "q",
                "limit": 7,
                "year_min": 2021,
                "fields_of_study": ["Computer Science"],
                "add_to_library": True,
                "import_top_n": 2,
            },
            "rka_search_semantic_scholar",
            {
                "query": "q",
                "limit": 7,
                "year_min": 2021,
                "fields_of_study": ["Computer Science"],
                "add_to_library": True,
                "import_top_n": 2,
                "project_id": "prj_x",
            },
        ),
        (
            {
                "operation": "search_arxiv",
                "project_id": "prj_x",
                "query": "q",
                "limit": 7,
                "year_min": 2021,
                "sort_by": "submittedDate",
                "add_to_library": True,
                "import_top_n": 2,
            },
            "rka_search_arxiv",
            {
                "query": "q",
                "limit": 7,
                "year_min": 2021,
                "sort_by": "submittedDate",
                "add_to_library": True,
                "import_top_n": 2,
                "project_id": "prj_x",
            },
        ),
    ],
)
async def test_every_top_level_field_reaches_the_handler(monkeypatch, call, handler, expected):
    seen: dict[str, Any] = {}

    def lookup(name):
        async def record(**kwargs):
            seen["name"] = name
            seen["kwargs"] = kwargs
            return "ok"

        return record

    monkeypatch.setattr(verb_dispatch, "_legacy", lookup)
    await verb_dispatch.dispatch_execute_typed(_EXECUTE.validate_python(call))
    assert seen["name"] == handler
    assert seen["kwargs"] == expected
    # Each field the model declares is one the handler receives.
    model_fields = set(_EXECUTE.validate_python(call).model_fields) - {"operation"}
    assert model_fields == set(expected)


@pytest.mark.parametrize("operation", ["search_semantic_scholar", "search_arxiv"])
def test_defaults_reach_the_handler_unchanged(operation):
    args = _EXECUTE.validate_python({"operation": operation, "project_id": "prj_x", "query": "q"})
    assert args.limit == 10 and args.add_to_library is False and args.import_top_n is None


@pytest.mark.parametrize(
    "bad",
    [
        {"query": ""},
        {"query": "q", "limit": 0},
        {"query": "q", "limit": 51},
        {"query": "q", "import_top_n": 0},
        {"query": "q", "unknown_field": 1},
    ],
)
@pytest.mark.parametrize("operation", ["search_semantic_scholar", "search_arxiv"])
def test_invalid_arguments_are_rejected_before_dispatch(operation, bad):
    with pytest.raises(ValidationError):
        _EXECUTE.validate_python({"operation": operation, "project_id": "prj_x", **bad})


def test_arxiv_sort_is_an_enum_and_semantic_scholar_has_none():
    with pytest.raises(ValidationError):
        _EXECUTE.validate_python(
            {"operation": "search_arxiv", "project_id": "prj_x", "query": "q", "sort_by": "date"}
        )
    with pytest.raises(ValidationError):
        _EXECUTE.validate_python(
            {
                "operation": "search_semantic_scholar",
                "project_id": "prj_x",
                "query": "q",
                "sort_by": "relevance",
            }
        )
    assert OPERATIONS_SCHEMA["search_arxiv"]["enums"]["arxiv_sort"] == [
        "relevance",
        "lastUpdatedDate",
        "submittedDate",
    ]


def test_operations_are_preview_text_literature_writes():
    for operation in ("search_semantic_scholar", "search_arxiv"):
        entry = OPERATIONS_SCHEMA[operation]
        assert entry["tool"] == "rka_execute"
        assert entry["category"] == "literature"
        assert entry["result_format"] == "text"
        assert operation_maturity(operation) == "preview"


# ---------------------------------------------------------------------------
# Through the MCP tool, with the network mocked
# ---------------------------------------------------------------------------


@pytest.fixture
def network(monkeypatch):
    """Route every httpx client to one mock transport and record requests."""
    requests: list[httpx.Request] = []
    state: dict[str, Any] = {"fail": False, "literature_status": 201}
    original = httpx.AsyncClient

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        host = request.url.host
        if state["fail"] and host in {"api.semanticscholar.org", "export.arxiv.org"}:
            raise httpx.ConnectError("synthetic outage", request=request)
        if host == "api.semanticscholar.org":
            return httpx.Response(200, json=S2_PAPERS)
        if host == "export.arxiv.org":
            return httpx.Response(200, text=ARXIV_FEED)
        if request.url.path == "/api/literature" and request.method == "POST":
            n = sum(1 for r in requests if r.url.path == "/api/literature")
            return httpx.Response(state["literature_status"], json={"id": f"lit_{n}"})
        if request.url.path == "/api/hooks/fire":
            return httpx.Response(200, json={})
        raise AssertionError(f"unexpected request {request.method} {request.url}")

    class MockClient(original):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handle)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", MockClient)
    return requests, state


async def call(**arguments) -> types.CallToolResult:
    request = types.CallToolRequest(
        params=types.CallToolRequestParams(name="rka_execute", arguments={"args": arguments})
    )
    handler = server.mcp._mcp_server.request_handlers[types.CallToolRequest]
    return (await handler(request)).root


def text_of(result: types.CallToolResult) -> str:
    return "\n".join(b.text for b in result.content if isinstance(b, types.TextContent))


def literature_posts(requests):
    return [r for r in requests if r.url.path == "/api/literature"]


async def test_semantic_scholar_lists_without_writing(network):
    requests, _ = network
    result = await call(
        operation="search_semantic_scholar",
        project_id="prj_x",
        query="needle",
        limit=5,
        year_min=2023,
        fields_of_study=["Computer Science", "Physics"],
    )
    assert not result.isError, text_of(result)
    assert "Found 3 papers" in text_of(result)
    (search,) = [r for r in requests if r.url.host == "api.semanticscholar.org"]
    params = search.url.params
    assert params["query"] == "needle"
    assert params["limit"] == "5"
    assert params["year"] == "2023-"
    assert params["fieldsOfStudy"] == "Computer Science,Physics"
    assert literature_posts(requests) == []


async def test_semantic_scholar_imports_only_the_first_n(network):
    requests, _ = network
    result = await call(
        operation="search_semantic_scholar",
        project_id="prj_x",
        query="needle",
        add_to_library=True,
        import_top_n=2,
    )
    assert not result.isError, text_of(result)
    posts = literature_posts(requests)
    assert [json.loads(p.content)["title"] for p in posts] == ["Paper 0", "Paper 1"]
    assert all(p.headers["X-RKA-Project"] == "prj_x" for p in posts)
    assert "Added 2 papers to library" in text_of(result)


async def test_arxiv_passes_sort_and_year_and_imports(network):
    requests, _ = network
    result = await call(
        operation="search_arxiv",
        project_id="prj_x",
        query="ti:transformer",
        limit=3,
        year_min=2024,
        sort_by="submittedDate",
        add_to_library=True,
    )
    assert not result.isError, text_of(result)
    (search,) = [r for r in requests if r.url.host == "export.arxiv.org"]
    params = search.url.params
    assert params["sortBy"] == "submittedDate"
    assert params["max_results"] == "3"
    assert "submittedDate:[202401010000" in params["search_query"]
    assert len(literature_posts(requests)) == 3
    assert "Found 3 arXiv papers" in text_of(result)


@pytest.mark.parametrize(
    ("operation", "source"),
    [("search_semantic_scholar", "semantic_scholar"), ("search_arxiv", "arxiv")],
)
async def test_a_failed_search_is_a_tool_error(network, operation, source):
    requests, state = network
    state["fail"] = True
    result = await call(operation=operation, project_id="prj_x", query="needle")
    assert result.isError
    text = text_of(result)
    body = json.loads(text[text.index("{") :])
    assert body["error"] == "literature_search_failed"
    assert body["source"] == source
    assert literature_posts(requests) == []
