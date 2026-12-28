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
from rka.mcp.server import _arxiv_search_query
from tests.test_mcp.protocol_call import call_tool
from tests.test_mcp.shared_patch import patch_shared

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
    # literature_statuses: per-POST status codes, consumed in order; 201
    # when exhausted. "dup" answers the 409 of a DOI already in the library.
    state: dict[str, Any] = {"fail": False, "literature_statuses": []}
    original = httpx.AsyncClient

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        host = request.url.host
        if state["fail"] and host in {"api.semanticscholar.org", "export.arxiv.org"}:
            raise httpx.ConnectError("synthetic outage", request=request)
        if host == "api.semanticscholar.org":
            if state.get("rate_limit"):
                state["rate_limit"] -= 1
                return httpx.Response(
                    429, headers=state.get("headers", {}), text="private upstream detail"
                )
            return httpx.Response(200, json=S2_PAPERS)
        if host == "export.arxiv.org":
            return httpx.Response(200, text=ARXIV_FEED)
        if request.url.path == "/api/literature" and request.method == "POST":
            n = sum(1 for r in requests if r.url.path == "/api/literature")
            status = state["literature_statuses"].pop(0) if state["literature_statuses"] else 201
            if status == "dup":
                doi = json.loads(request.content).get("doi", "10.0/none")
                return httpx.Response(
                    409,
                    json={
                        "error": "literature_doi_conflict",
                        "detail": f"DOI {doi!r} is already in this project's library",
                        "existing_id": f"lit_held_{n}",
                        "doi": doi,
                    },
                )
            if status != 201:
                return httpx.Response(status, json={"detail": f"synthetic {status}"})
            return httpx.Response(201, json={"id": f"lit_{n}"})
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
    return await call_tool(server.mcp, "rka_execute", {"args": arguments})


def text_of(result: types.CallToolResult) -> str:
    return "\n".join(b.text for b in result.content if isinstance(b, types.TextContent))


def literature_posts(requests):
    return [r for r in requests if r.url.path == "/api/literature"]


@pytest.mark.parametrize(
    "rejections, retry_after, expected_wait, failed",
    [
        (1, None, 1, False),
        (2, "2", 2, True),
        (1, "90", None, True),
        (1, "unrecognized", None, True),
    ],
)
async def test_semantic_scholar_rate_limit_retries_only_the_read(
    network, monkeypatch, rejections, retry_after, expected_wait, failed
):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from rka.mcp.handlers import academic_search

    wait = AsyncMock()
    monkeypatch.setattr(academic_search, "asyncio", SimpleNamespace(sleep=wait))
    monkeypatch.delenv("SEMANTIC_SCHOLAR_API_KEY", raising=False)
    requests, state = network
    state["rate_limit"] = rejections
    if retry_after:
        state["headers"] = {"Retry-After": retry_after}
    result = await call(
        operation="search_semantic_scholar",
        project_id="prj_x",
        query="needle",
        add_to_library=True,
        import_top_n=1,
    )
    assert result.is_error == failed, text_of(result)
    if expected_wait:
        wait.assert_awaited_once_with(expected_wait)
    else:
        wait.assert_not_awaited()
    assert len([r for r in requests if r.url.host == "api.semanticscholar.org"]) == (
        2 if expected_wait else 1
    )
    assert len(literature_posts(requests)) == (0 if failed else 1)
    if failed:
        assert "429" in text_of(result)
        assert "mcp-credentials" in text_of(result)
        assert "private upstream detail" not in text_of(result)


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
    assert not result.is_error, text_of(result)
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
    assert not result.is_error, text_of(result)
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
    assert not result.is_error, text_of(result)
    (search,) = [r for r in requests if r.url.host == "export.arxiv.org"]
    assert search.url.scheme == "https"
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
    assert result.is_error
    text = text_of(result)
    body = json.loads(text[text.index("{") :])
    assert body["error"] == "literature_search_failed"
    assert body["source"] == source
    assert literature_posts(requests) == []


# ---------------------------------------------------------------------------
# Imports report every paper that was not added
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("operation", ["search_semantic_scholar", "search_arxiv"])
async def test_all_imports_failing_is_a_tool_error(network, operation):
    requests, state = network
    state["literature_statuses"] = [500, 500, 500]
    result = await call(
        operation=operation, project_id="prj_x", query="needle", add_to_library=True
    )
    assert result.is_error
    text = text_of(result)
    body = json.loads(text[text.index("{") :])
    assert body["error"] == "literature_import_failed"
    assert body["results"] == 3 and body["attempted"] == 3 and body["added"] == 0
    assert len(body["failures"]) == 3
    # The reason no longer guesses that a 500 may be a held DOI (#263).
    assert all(f["reason"] == "HTTP 500: synthetic 500" for f in body["failures"])
    assert len(literature_posts(requests)) == 3


@pytest.mark.parametrize("operation", ["search_semantic_scholar", "search_arxiv"])
async def test_partial_import_names_each_failure(network, operation):
    _, state = network
    state["literature_statuses"] = [201, 422, 201]
    result = await call(
        operation=operation, project_id="prj_x", query="needle", add_to_library=True
    )
    assert not result.is_error, text_of(result)
    text = text_of(result)
    assert "Added 2 of 3 papers to library" in text
    assert "HTTP 422: synthetic 422" in text
    assert text.count("→ Added as") == 2 and text.count("→ Not added:") == 1


@pytest.mark.parametrize("operation", ["search_semantic_scholar", "search_arxiv"])
async def test_all_imports_succeeding_reads_as_before(network, operation):
    result = await call(
        operation=operation, project_id="prj_x", query="needle", add_to_library=True
    )
    assert not result.is_error
    text = text_of(result)
    assert "✅ Added 3 papers to library" in text
    assert "Not added" not in text


# ---------------------------------------------------------------------------
# A DOI already in the library is not a failure (#263)
# ---------------------------------------------------------------------------
# arXiv results carry no DOI today, so the backend cannot answer them 409;
# both handlers share the import path, which is what these tests cover.


@pytest.mark.parametrize("operation", ["search_semantic_scholar", "search_arxiv"])
async def test_all_papers_already_in_library_is_not_an_error(network, operation):
    _, state = network
    state["literature_statuses"] = ["dup", "dup", "dup"]
    result = await call(
        operation=operation, project_id="prj_x", query="needle", add_to_library=True
    )
    assert not result.is_error, text_of(result)
    text = text_of(result)
    assert text.count("→ Already in library: lit_held_") == 3
    assert "→ Added as" not in text and "Not added" not in text
    assert text.endswith("✅ Added 0 of 3 papers to library; 3 already in library")


@pytest.mark.parametrize("operation", ["search_semantic_scholar", "search_arxiv"])
async def test_added_and_already_present(network, operation):
    _, state = network
    state["literature_statuses"] = [201, "dup", 201]
    result = await call(
        operation=operation, project_id="prj_x", query="needle", add_to_library=True
    )
    assert not result.is_error, text_of(result)
    text = text_of(result)
    assert "→ Already in library: lit_held_2" in text
    assert text.count("→ Added as") == 2
    assert text.endswith("✅ Added 2 of 3 papers to library; 1 already in library")


@pytest.mark.parametrize("operation", ["search_semantic_scholar", "search_arxiv"])
async def test_added_already_present_and_failed(network, operation):
    _, state = network
    state["literature_statuses"] = [201, "dup", 500]
    result = await call(
        operation=operation, project_id="prj_x", query="needle", add_to_library=True
    )
    assert not result.is_error, text_of(result)
    text = text_of(result)
    assert text.count("→ Added as") == 1
    assert text.count("→ Already in library:") == 1
    assert text.count("→ Not added:") == 1
    assert "⚠️ Added 1 of 3 papers to library; 1 already in library. Not added:" in text
    assert text.endswith(": HTTP 500: synthetic 500")
    assert "answers 500" not in text


@pytest.mark.parametrize("operation", ["search_semantic_scholar", "search_arxiv"])
async def test_already_present_and_failed_without_any_added(network, operation):
    _, state = network
    state["literature_statuses"] = ["dup", 500, 422]
    result = await call(
        operation=operation, project_id="prj_x", query="needle", add_to_library=True
    )
    # One paper is in the library, so this is a partial import, not a failure.
    assert not result.is_error, text_of(result)
    text = text_of(result)
    assert "⚠️ Added 0 of 3 papers to library; 1 already in library. Not added:" in text
    assert text.count("→ Not added:") == 2


@pytest.mark.parametrize("operation", ["search_semantic_scholar", "search_arxiv"])
async def test_a_409_that_is_not_a_doi_conflict_is_a_failure(network, operation):
    _, state = network
    state["literature_statuses"] = [409, 409, 409]
    result = await call(
        operation=operation, project_id="prj_x", query="needle", add_to_library=True
    )
    assert result.is_error
    text = text_of(result)
    body = json.loads(text[text.index("{") :])
    assert body["error"] == "literature_import_failed"
    assert all(f["reason"] == "HTTP 409: synthetic 409" for f in body["failures"])


async def test_arxiv_imports_only_the_first_n(network):
    requests, _ = network
    result = await call(
        operation="search_arxiv",
        project_id="prj_x",
        query="needle",
        add_to_library=True,
        import_top_n=2,
    )
    assert not result.is_error, text_of(result)
    posts = literature_posts(requests)
    assert [json.loads(p.content)["title"] for p in posts] == ["Preprint 0", "Preprint 1"]
    assert "Added 2 papers to library" in text_of(result)


async def test_an_import_exception_is_reported(network, monkeypatch):
    async def boom(project_id, body):
        return "failed", "ConnectError: backend down"

    patch_shared(monkeypatch, "_add_search_result", boom)
    result = await call(
        operation="search_arxiv", project_id="prj_x", query="needle", add_to_library=True
    )
    assert result.is_error
    assert "ConnectError: backend down" in text_of(result)


# ---------------------------------------------------------------------------
# arXiv query building
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("transformer latency", "all:transformer latency"),
        ("ti:transformer AND abs:latency", "ti:transformer AND abs:latency"),
        ("au:vaswani", "au:vaswani"),
        ("cat:cs.LG", "cat:cs.LG"),
        ("all:attention", "all:attention"),
        ("jr:nature OR co:appendix", "jr:nature OR co:appendix"),
        ("rn:TR-1 id:2401.00001", "rn:TR-1 id:2401.00001"),
        # A colon that is not an arXiv field prefix is still a free-text query.
        ("ratio:3 results", "all:ratio:3 results"),
        ("titanium alloys", "all:titanium alloys"),
    ],
)
def test_arxiv_query_adds_all_only_without_a_field_prefix(query, expected):
    assert _arxiv_search_query(query) == expected


def test_arxiv_year_min_uses_spaces_not_literal_plus():
    built = _arxiv_search_query("ti:transformer", 2024)
    assert built == "(ti:transformer) AND submittedDate:[202401010000 TO 999912312359]"
    assert "+" not in built


async def test_encoded_arxiv_url_has_field_prefix_and_no_encoded_plus(network):
    requests, _ = network
    await call(
        operation="search_arxiv",
        project_id="prj_x",
        query="ti:transformer AND abs:latency",
        year_min=2024,
    )
    (search,) = [r for r in requests if r.url.host == "export.arxiv.org"]
    raw = str(search.url)
    assert "%2B" not in raw, raw
    assert "all%3Ati" not in raw and "all:ti" not in raw, raw
    assert search.url.params["search_query"] == (
        "(ti:transformer AND abs:latency) AND submittedDate:[202401010000 TO 999912312359]"
    )
    # Spaces travel as '+' (form encoding), which arXiv reads as spaces.
    assert "search_query=%28ti%3Atransformer+AND+abs%3Alatency%29+AND+" in raw, raw
