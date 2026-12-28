"""Academic search handlers (Semantic Scholar and arXiv).

Internal handlers reached through the typed ``rka_query`` / ``rka_execute``
dispatch; moved verbatim out of ``rka/mcp/server.py`` (#182).
``rka.mcp.server`` re-exports every name defined here.
"""

from __future__ import annotations

import asyncio
import httpx
import re

from rka.mcp.result import (
    error_result,
)
from rka.mcp.core import (
    _client,
    _literature_doi_conflict_body,
    _raise_with_detail,
    tool,
)


# ============================================================
# Academic Search (Semantic Scholar + arXiv)
# ============================================================


def _failure_reason(response: httpx.Response) -> str:
    """One line naming why a literature create did not succeed."""
    try:
        detail = response.json().get("detail")
    except Exception:
        detail = None
    text = detail if isinstance(detail, str) and detail else response.text[:200]
    return f"HTTP {response.status_code}: {text or 'no detail'}"


async def _add_search_result(project_id: str, body: dict) -> tuple[str, str]:
    """Create one literature entry from a search result.

    Returns ``("added", lit_id)``, ``("present", existing_id)`` when the DOI is
    already in this project's library, or ``("failed", reason)``, so the
    caller can report every paper that was not added.
    """
    try:
        async with _client(project_id) as c:
            resp = await c.post(
                "/api/literature", json={k: v for k, v in body.items() if v is not None}
            )
    except Exception as exc:
        return "failed", f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
    if resp.status_code == 201:
        try:
            return "added", resp.json()["id"]
        except Exception:
            return "failed", "HTTP 201 without an entry id"
    conflict = _literature_doi_conflict_body(resp)
    if conflict is not None:
        return "present", conflict["existing_id"]
    return "failed", _failure_reason(resp)


def _record_import(
    lines: list[str],
    outcome: tuple[str, str],
    *,
    title: str,
    added: list[str],
    present: list[str],
    failures: list[dict[str, str]],
) -> None:
    """Add one paper's import outcome to the listing and the tallies."""
    status, value = outcome
    if status == "added":
        added.append(value)
        lines.append(f"   → Added as {value}")
    elif status == "present":
        present.append(value)
        lines.append(f"   → Already in library: {value}")
    else:
        failures.append({"title": title, "reason": value or "unknown"})
        lines.append(f"   → Not added: {value}")


def _import_outcome(
    lines: list[str],
    *,
    source: str,
    results: int,
    added: list[str],
    present: list[str],
    failures: list[dict[str, str]],
) -> str:
    """Finish a search result: report the import, or fail if nothing reached the library.

    A paper whose DOI is already in the library is not a failure: it is
    counted apart from both the papers added and the papers not added.
    """
    attempted = len(added) + len(present) + len(failures)
    if attempted and not added and not present:
        # Every attempted import failed: report it as a tool error (#183),
        # never as a listing that reads like success.
        return error_result(
            {
                "error": "literature_import_failed",
                "source": source,
                "results": results,
                "attempted": attempted,
                "added": 0,
                "failures": failures,
            }
        )
    if not attempted:
        return "\n".join(lines)
    if not present and not failures:
        lines.append(f"\n✅ Added {len(added)} papers to library")
        return "\n".join(lines)
    summary = f"Added {len(added)} of {attempted} papers to library"
    if present:
        summary += f"; {len(present)} already in library"
    if failures:
        lines.append(f"\n⚠️ {summary}. Not added:")
        lines.extend(f"  - {f['title']}: {f['reason']}" for f in failures)
    else:
        lines.append(f"\n✅ {summary}")
    return "\n".join(lines)


_ARXIV_FIELD_PREFIX = re.compile(r"(?<![A-Za-z0-9_])(?:ti|au|abs|co|jr|cat|rn|id|all):")


def _arxiv_search_query(query: str, year_min: int | None = None) -> str:
    """Build an arXiv ``search_query`` value (unencoded; httpx encodes it).

    A query that already names an arXiv field (``ti:``, ``au:``, ``abs:``,
    ``co:``, ``jr:``, ``cat:``, ``rn:``, ``id:``, ``all:``) is sent as
    written; any other query searches all fields. Terms are joined with
    spaces, which become ``+`` in the URL: a literal ``+`` would be encoded
    as ``%2B`` and reach arXiv as a plus sign.
    """
    search = query if _ARXIV_FIELD_PREFIX.search(query) else f"all:{query}"
    if year_min:
        # arXiv dates are YYYYMMDDHHMM; Jan 1 00:00 covers the whole year.
        # The documented range form names both bounds.
        search = f"({search}) AND submittedDate:[{year_min}01010000 TO 999912312359]"
    return search


@tool(category="literature")
async def rka_search_semantic_scholar(
    query: str,
    limit: int = 10,
    year_min: int | None = None,
    fields_of_study: list[str] | None = None,
    add_to_library: bool = False,
    import_top_n: int | None = None,
    *,
    project_id: str,
) -> str:
    """Search Semantic Scholar for academic papers.

    Args:
        query: Search query
        limit: Max results (default: 10)
        year_min: Minimum publication year filter
        fields_of_study: Filter by field (e.g. ["Computer Science"]); sent as
            Semantic Scholar's ``fieldsOfStudy``.
        add_to_library: If true, automatically add results to RKA literature
        import_top_n: When add_to_library=True, import only the first N
            results. None = import all returned. Ignored when
            add_to_library=False.
    """
    import httpx as hx

    params = {"query": query, "limit": min(limit, 50)}
    fields = "title,authors,year,venue,abstract,externalIds,url,citationCount"
    params["fields"] = fields
    if year_min:
        params["year"] = f"{year_min}-"
    if fields_of_study:
        # Semantic Scholar takes a comma-separated list. Until 3.1 this
        # argument was accepted and silently ignored.
        params["fieldsOfStudy"] = ",".join(fields_of_study)

    import os

    headers: dict[str, str] = {}
    s2_key = os.environ.get("SEMANTIC_SCHOLAR_API_KEY")
    if s2_key:
        headers["x-api-key"] = s2_key

    try:
        async with hx.AsyncClient(timeout=15.0, headers=headers) as client:
            url = "https://api.semanticscholar.org/graph/v1/paper/search"
            r = await client.get(url, params=params)
            if r.status_code == 429:
                # Retry only the idempotent lookup. Respect long, dated or
                # unfamiliar Retry-After hints by deferring to the caller.
                delay = r.headers.get("retry-after", "1").strip()
                if delay in {"0", "1", "2", "3"}:
                    await asyncio.sleep(max(1, int(delay)))
                    r = await client.get(url, params=params)
                if r.status_code == 429:
                    msg = "Semantic Scholar rate limit (429). Wait before searching again."
                    if not s2_key:
                        msg += " For more frequent searches, see the mcp-credentials guide for SEMANTIC_SCHOLAR_API_KEY."
                    return error_result(
                        {
                            "error": "literature_search_failed",
                            "source": "semantic_scholar",
                            "message": msg,
                        }
                    )
            _raise_with_detail(r)
            data = r.json()
    except Exception as exc:
        # A failed search is a tool error, not a result (#183).
        return error_result(
            {
                "error": "literature_search_failed",
                "source": "semantic_scholar",
                "message": str(exc) or type(exc).__name__,
            }
        )

    papers = data.get("data", [])
    if not papers:
        return f"No results for '{query}'"

    lines = [f"Found {data.get('total', len(papers))} papers (showing {len(papers)}):"]
    added_ids: list[str] = []
    present_ids: list[str] = []
    failures: list[dict[str, str]] = []

    # v2.7.0a2 Decision 2 (Option C): import_top_n caps the slice of
    # results that get imported when add_to_library=True. None means
    # "import all returned"; the listing itself is always full-length.
    to_import = papers[:import_top_n] if (add_to_library and import_top_n is not None) else papers
    import_set = {id(p) for p in to_import}

    for p in papers:
        authors = ", ".join(a.get("name", "") for a in (p.get("authors") or [])[:3])
        if len(p.get("authors") or []) > 3:
            authors += " et al."
        doi = (p.get("externalIds") or {}).get("DOI", "")
        cites = p.get("citationCount", 0)

        lines.append(f"\n📄 {p.get('title', 'Untitled')}")
        lines.append(f"   {authors} ({p.get('year', '?')}) — {p.get('venue', 'Unknown')}")
        if doi:
            lines.append(f"   DOI: {doi}")
        lines.append(f"   Citations: {cites}")
        if p.get("abstract"):
            lines.append(f"   {p['abstract'][:200]}...")

        if add_to_library and id(p) in import_set:
            title = p.get("title", "Untitled")
            outcome = await _add_search_result(
                project_id,
                {
                    "title": title,
                    "authors": [a.get("name", "") for a in (p.get("authors") or [])],
                    "year": p.get("year"),
                    "venue": p.get("venue"),
                    "doi": doi or None,
                    "url": p.get("url"),
                    "abstract": p.get("abstract"),
                    "added_by": "import",
                },
            )
            _record_import(
                lines,
                outcome,
                title=title,
                added=added_ids,
                present=present_ids,
                failures=failures,
            )

    return _import_outcome(
        lines,
        source="semantic_scholar",
        results=len(papers),
        added=added_ids,
        present=present_ids,
        failures=failures,
    )


@tool(category="literature")
async def rka_search_arxiv(
    query: str,
    limit: int = 10,
    sort_by: str = "relevance",
    add_to_library: bool = False,
    import_top_n: int | None = None,
    year_min: int | None = None,
    *,
    project_id: str,
) -> str:
    """Search arXiv for preprints and papers.

    Args:
        query: Search query. A query that names an arXiv field (au:surname,
            ti:keyword, ...) is sent as written; otherwise all fields are searched.
        limit: Max results (default: 10)
        sort_by: relevance | lastUpdatedDate | submittedDate
        add_to_library: If true, automatically add results to RKA literature
        import_top_n: When add_to_library=True, import only the first N
            results. None = import all returned. Ignored when
            add_to_library=False.
        year_min: Minimum submission year. Translates to an arXiv
            `submittedDate:[YYYY01010000 TO 999912312359]` range joined to
            the query with AND.
    """
    import httpx as hx

    params = {
        "search_query": _arxiv_search_query(query, year_min),
        "max_results": min(limit, 50),
        "sortBy": sort_by,
        "sortOrder": "descending",
    }

    try:
        async with hx.AsyncClient(timeout=15.0) as client:
            r = await client.get("https://export.arxiv.org/api/query", params=params)
            _raise_with_detail(r)
            xml_text = r.text
    except Exception as exc:
        # A failed search is a tool error, not a result (#183).
        return error_result(
            {
                "error": "literature_search_failed",
                "source": "arxiv",
                "message": str(exc) or type(exc).__name__,
            }
        )

    # Parse Atom XML (lightweight, no external dep)
    import re

    entries = re.findall(r"<entry>(.*?)</entry>", xml_text, re.DOTALL)
    if not entries:
        return f"No arXiv results for '{query}'"

    lines = [f"Found {len(entries)} arXiv papers:"]
    added_ids: list[str] = []
    present_ids: list[str] = []
    failures: list[dict[str, str]] = []

    # v2.7.0a2 Decision 2 (Option C): import_top_n caps the slice of
    # results that get imported when add_to_library=True. None = import
    # all returned. The listing itself remains full-length.
    to_import_entries = (
        entries[:import_top_n] if (add_to_library and import_top_n is not None) else entries
    )
    import_xml_set = set(to_import_entries)

    for entry_xml in entries:
        title = _xml_text(entry_xml, "title").replace("\n", " ").strip()
        summary = _xml_text(entry_xml, "summary").replace("\n", " ").strip()
        published = _xml_text(entry_xml, "published")[:10]
        year = int(published[:4]) if published else None
        arxiv_id = _xml_text(entry_xml, "id")

        # Extract authors
        authors = re.findall(r"<name>(.*?)</name>", entry_xml)

        # Extract categories
        categories = re.findall(r'category term="([^"]+)"', entry_xml)

        author_str = ", ".join(authors[:3])
        if len(authors) > 3:
            author_str += " et al."

        lines.append(f"\n📄 {title}")
        lines.append(f"   {author_str} ({published})")
        lines.append(f"   arXiv: {arxiv_id}")
        if categories:
            lines.append(f"   Categories: {', '.join(categories[:3])}")
        if summary:
            lines.append(f"   {summary[:200]}...")

        if add_to_library and entry_xml in import_xml_set:
            outcome = await _add_search_result(
                project_id,
                {
                    "title": title,
                    "authors": authors,
                    "year": year,
                    "url": arxiv_id,
                    "abstract": summary,
                    "added_by": "import",
                },
            )
            _record_import(
                lines,
                outcome,
                title=title,
                added=added_ids,
                present=present_ids,
                failures=failures,
            )

    return _import_outcome(
        lines,
        source="arxiv",
        results=len(entries),
        added=added_ids,
        present=present_ids,
        failures=failures,
    )


def _xml_text(xml: str, tag: str) -> str:
    """Extract text from first occurrence of <tag>...</tag>."""
    import re

    m = re.search(rf"<{tag}[^>]*>(.*?)</{tag}>", xml, re.DOTALL)
    return m.group(1).strip() if m else ""
