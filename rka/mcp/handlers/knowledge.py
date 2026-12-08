"""Knowledge management handlers: journal notes, literature and decisions.

Internal handlers reached through the typed ``rka_query`` / ``rka_execute``
dispatch; moved verbatim out of ``rka/mcp/server.py`` (#182).
``rka.mcp.server`` re-exports every name defined here.
"""

from __future__ import annotations

import json

from rka.mcp._enums import (
    JournalCaptureModeLit,
)
from rka.mcp.result import ErrorResult, error_result
from rka.mcp.core import (
    _client,
    _raise_with_detail,
    _record_entity,
    _session,
    ConfidenceLiteral,
    DecidedByLiteral,
    DecisionKindLiteral,
    ImportanceLiteral,
    SourceLiteral,
    tool,
)


# ============================================================
# Knowledge Management
# ============================================================


def _literature_doi_conflict(response) -> ErrorResult | None:
    """A tool error naming the entry that holds the DOI, for that 409 only.

    The body carries ``existing_id`` and ``doi`` so the caller can update the
    existing entry instead. Any other non-success answer returns None and is
    raised as before.
    """
    if response.status_code != 409:
        return None
    try:
        body = response.json()
    except ValueError:
        return None
    if not isinstance(body, dict) or body.get("error") != "literature_doi_conflict":
        return None
    existing_id = body.get("existing_id")
    return error_result(
        {
            "error": "literature_doi_conflict",
            "message": (
                f"{body.get('detail') or 'The DOI is already in this project.'} "
                "Nothing was written; to change that entry use "
                f"rka_execute(operation='update_literature', id='{existing_id}')."
            ),
            "existing_id": existing_id,
            "doi": body.get("doi"),
        }
    )


def _note_creation_message(entry: dict, request_id: str | None) -> str:
    if request_id is None:
        return f"Created {entry['id']} [{entry['type']}] confidence={entry['confidence']}"
    return (
        f"Acknowledged {entry['id']} [{entry['type']}] request_id={request_id}. "
        "Original creation snapshot, not current note state. "
        "Read note_write_receipt with this project_id/request_id to verify the receipt."
    )


@tool(category="core")
async def rka_add_note(
    content: str,
    type: str = "note",
    source: SourceLiteral = "executor",
    phase: str | None = None,
    verbatim_input: str | None = None,
    related_decisions: list[str] | None = None,
    related_literature: list[str] | None = None,
    related_mission: str | None = None,
    supersedes: str | None = None,
    confidence: ConfidenceLiteral = "hypothesis",
    importance: ImportanceLiteral = "normal",
    tags: list[str] | None = None,
    summary: str | None = None,
    status: str | None = None,
    pinned: bool | None = None,
    *,
    project_id: str,
    capture_mode: JournalCaptureModeLit = "unknown",
    request_id: str | None = None,
) -> str:
    """PRIMARY FIELD: content. Add a research journal entry.

    Args:
        content: The note content (PRIMARY FIELD — Brain's analysis when recording PI input)
        type: Entry type — note | log | directive (legacy types like finding/insight/methodology are auto-mapped)
        source: Who created this — brain | executor | pi | llm | web_ui | system
        phase: Research phase (uses current if omitted)
        verbatim_input: PI's exact words when recording PI input (preserves intellectual attribution)
        related_decisions: Decision IDs this note relates to
        related_literature: Literature IDs this note references
        related_mission: Mission ID this note belongs to
        supersedes: ID of an older note this one replaces
        confidence: hypothesis | tested | verified | superseded | retracted
        importance: critical | high | normal | low
        tags: Optional tags for categorization (e.g. ["anomaly-detection", "methodology"])
        summary: Optional short summary of the entry
        status: draft | active | superseded | retracted (defaults to active)
        pinned: Whether to pin the entry for quick access
        capture_mode: unknown (default), raw_capture, or agent_restatement. Raw creation
            retains supplied verbatim_input or snapshots content exactly when absent.
        request_id: Optional stable creation key. Retries replay the original snapshot.
    """
    # v2.7.0.7 — summary/status/pinned now forwarded. NoteCreate accepts them
    # but the adapter previously omitted them, so the RecordNoteArgs typed
    # surface advertised fields that were silently dropped before the POST.
    async with _client(project_id) as c:
        body = {
            "content": content,
            "type": type,
            "source": source,
            "phase": phase,
            "verbatim_input": verbatim_input,
            "related_decisions": related_decisions,
            "related_literature": related_literature,
            "related_mission": related_mission,
            "supersedes": supersedes,
            "confidence": confidence,
            "importance": importance,
            "tags": tags,
            "summary": summary,
            "status": status,
            "pinned": pinned,
            "capture_mode": capture_mode,
            "request_id": request_id,
        }
        r = await c.post("/api/notes", json={k: v for k, v in body.items() if v is not None})
        _raise_with_detail(r)
        d = r.json()
        _record_entity("journal", d["id"], content)
        return _note_creation_message(d, request_id)


@tool(category="journal")
async def rka_update_note(
    id: str,
    content: str | None = None,
    summary: str | None = None,
    type: str | None = None,
    confidence: str | None = None,
    importance: str | None = None,
    status: str | None = None,
    pinned: bool | None = None,
    verbatim_input: str | None = None,
    related_decisions: list[str] | None = None,
    related_literature: list[str] | None = None,
    related_mission: str | None = None,
    tags: list[str] | None = None,
    phase: str | None = None,
    source: str | None = None,
    *,
    project_id: str,
) -> str:
    """PRIMARY FIELD: id (plus content for the body update).
    Update an existing journal entry.

    Args:
        id: The note ID to update (PRIMARY FIELD — required addressing key)
        content: New content (the canonical body field for the update)
        summary: New short summary
        type: New type — note | log | directive
        confidence: New confidence level — hypothesis | tested | verified | superseded | retracted
        importance: New importance level — critical | high | normal | low
        status: New lifecycle status — draft | active | superseded | retracted
        pinned: Whether the journal entry is pinned
        verbatim_input: Deprecated for updates; use rka_correct_note_attribution
        related_decisions: Decision IDs this note relates to
        related_literature: Literature IDs this note references
        related_mission: Mission ID this note belongs to
        tags: Tags for categorization
        phase: Research phase (e.g. planning | development | design | experiment)
        source: Deprecated for updates; use rka_correct_note_attribution
    """
    async with _client(project_id) as c:
        body = {
            "content": content,
            "summary": summary,
            "type": type,
            "confidence": confidence,
            "importance": importance,
            "status": status,
            "pinned": pinned,
            "verbatim_input": verbatim_input,
            "related_decisions": related_decisions,
            "related_literature": related_literature,
            "related_mission": related_mission,
            "tags": tags,
            "phase": phase,
            "source": source,
        }
        filtered = {k: v for k, v in body.items() if v is not None}
        r = await c.put(f"/api/notes/{id}", json=filtered)
        _raise_with_detail(r)
        changed = list(filtered.keys())
        return f"Updated {id} fields={','.join(changed)}"


@tool(category="journal")
async def rka_correct_note_attribution(
    id: str,
    expected_revision: int,
    request_id: str,
    actor: str,
    reason: str,
    source: str,
    verbatim_input: str | None,
    *,
    project_id: str,
    capture_mode: JournalCaptureModeLit | None = None,
) -> str:
    """Correct source/original with an explicit reason and attribution revision.

    Actor is a caller declaration, not authentication. Exact retries return
    the original immutable correction, even if later corrections exist.
    """
    from rka.models.journal import JournalAttributionCorrection

    data = JournalAttributionCorrection(
        expected_revision=expected_revision,
        request_id=request_id,
        actor=actor,
        reason=reason,
        source=source,
        verbatim_input=verbatim_input,
        capture_mode=capture_mode,
    )
    async with _client(project_id) as c:
        response = await c.post(f"/api/notes/{id}/attribution-corrections", json=data.model_dump())
        _raise_with_detail(response)
        return json.dumps(response.json(), ensure_ascii=False)


@tool(category="journal")
async def rka_get_note_write_receipt(request_id: str, *, project_id: str) -> str:
    """Read an immutable creation acknowledgement, not the current journal entity."""
    from pydantic import TypeAdapter
    from rka.models.journal import JournalRequestId

    request_id = TypeAdapter(JournalRequestId).validate_python(request_id)
    async with _client(project_id) as c:
        response = await c.get(f"/api/notes/write-receipts/{request_id}")
        _raise_with_detail(response)
        return json.dumps(response.json(), ensure_ascii=False)


@tool(category="journal")
async def rka_get_note_attribution_history(
    id: str,
    after_revision: int = 0,
    limit: int = 50,
    *,
    project_id: str,
) -> str:
    """Read project-scoped attribution corrections in ascending revision order."""
    async with _client(project_id) as c:
        response = await c.get(
            f"/api/notes/{id}/attribution-history",
            params={"after_revision": after_revision, "limit": limit},
        )
        _raise_with_detail(response)
        return json.dumps(response.json(), ensure_ascii=False)


@tool(category="literature")
async def rka_add_literature(
    title: str,
    authors: list[str] | None = None,
    year: int | None = None,
    venue: str | None = None,
    doi: str | None = None,
    url: str | None = None,
    bibtex: str | None = None,
    abstract: str | None = None,
    key_findings: list[str] | None = None,
    relevance: str | None = None,
    pdf_path: str | None = None,
    added_by: str = "brain",
    *,
    project_id: str,
    status: str | None = None,
    tags: list[str] | None = None,
    related_decisions: list[str] | None = None,
) -> str:
    """Add a literature entry (paper, article, etc.).

    Args:
        title: Paper title
        authors: Author list
        year: Publication year
        venue: Conference or journal name
        doi: Digital Object Identifier
        url: URL to the paper
        bibtex: Raw BibTeX entry
        abstract: Paper abstract
        key_findings: List of key findings
        relevance: How it relates to this project
        pdf_path: Local path to PDF
        added_by: Who added this — brain | executor | pi
        status: Initial reading status (defaults to to_read)
        tags: Free-form tags
        related_decisions: Decision IDs informed by this reference
    """
    async with _client(project_id) as c:
        body = {
            "title": title,
            "authors": authors,
            "year": year,
            "venue": venue,
            "doi": doi,
            "url": url,
            "bibtex": bibtex,
            "abstract": abstract,
            "key_findings": key_findings,
            "relevance": relevance,
            "pdf_path": pdf_path,
            "added_by": added_by,
            "status": status,
            "tags": tags,
            "related_decisions": related_decisions,
        }
        r = await c.post("/api/literature", json={k: v for k, v in body.items() if v is not None})
        conflict = _literature_doi_conflict(r)
        if conflict is not None:
            return conflict
        _raise_with_detail(r)
        d = r.json()
        _record_entity("literature", d["id"], d["title"])
        return f"Created {d['id']}: {d['title']}"


@tool(category="literature")
async def rka_update_literature(
    id: str,
    title: str | None = None,
    authors: list[str] | None = None,
    year: int | None = None,
    venue: str | None = None,
    doi: str | None = None,
    url: str | None = None,
    bibtex: str | None = None,
    pdf_path: str | None = None,
    abstract: str | None = None,
    status: str | None = None,
    key_findings: list[str] | None = None,
    methodology_notes: str | None = None,
    relevance: str | None = None,
    relevance_score: float | None = None,
    related_decisions: list[str] | None = None,
    notes: str | None = None,
    tags: list[str] | None = None,
    *,
    project_id: str,
) -> str:
    """Update a literature entry. Only provide fields you want to change.

    Args:
        id: Literature ID
        title: Updated paper title
        authors: Updated author list
        year: Updated publication year
        venue: Updated conference or journal name
        doi: Updated DOI
        url: Updated URL
        bibtex: Updated raw BibTeX entry
        pdf_path: Local path to PDF file
        abstract: Updated paper abstract
        status: to_read | reading | read | cited | excluded
        key_findings: Updated key findings list
        methodology_notes: Notes on methodology used in the paper
        relevance: How it relates to this project
        relevance_score: 0.0-1.0 relevance score
        related_decisions: Decision IDs this literature informs
        notes: Researcher annotations
        tags: Tags for categorization
    """
    async with _client(project_id) as c:
        body = {
            "title": title,
            "authors": authors,
            "year": year,
            "venue": venue,
            "doi": doi,
            "url": url,
            "bibtex": bibtex,
            "pdf_path": pdf_path,
            "abstract": abstract,
            "status": status,
            "key_findings": key_findings,
            "methodology_notes": methodology_notes,
            "relevance": relevance,
            "relevance_score": relevance_score,
            "related_decisions": related_decisions,
            "notes": notes,
            "tags": tags,
        }
        r = await c.put(
            f"/api/literature/{id}", json={k: v for k, v in body.items() if v is not None}
        )
        conflict = _literature_doi_conflict(r)
        if conflict is not None:
            return conflict
        _raise_with_detail(r)
        return f"Updated {id}"


@tool(category="literature")
async def rka_link_literature_to_zotero(
    id: str,
    *,
    project_id: str,
    zotero_key: str | None = None,
) -> dict:
    """Resolve a literature entry to its Zotero item key for full-text access.

    v2.7.0.2 (Bug 3): when ``zotero_key`` is supplied, the linker
    validates that key exists in the configured library via a direct GET
    on ``/items/<key>`` and persists it without running the five
    fuzzy-match strategies. This is the manual-override path for cases
    the matcher can't anchor on — standalone PDF attachments, working
    papers without bibliographic metadata, sector reports without DOIs.

    Default path (zotero_key omitted): tries five strategies in order:
    DOI -> arXiv ID -> URL -> ISBN -> title+author+year fuzzy match. On
    a confident match, the link is persisted (zotero_item_key +
    zotero_match_method). On weak/multiple matches, returns candidates
    for PI confirmation.

    Returns:
      {"zotero_item_key": "ABC12345", "matched_by": "explicit_key",
       "confidence": 1.0}                                              — explicit key, persisted
      {"zotero_item_key": "ABC12345", "matched_by": "doi"}              — strong match, persisted
      {"zotero_item_key": "ABC12345", "matched_by": "title_author_year",
       "confidence": 0.96}                                              — fuzzy but ratified
      {"zotero_item_key": null, "reason": "no_match"}                   — paper not in library; emit FULL-TEXT REQUEST
      {"zotero_item_key": null, "reason": "multiple_matches_below_threshold",
       "candidates": [...]}                                             — ask PI to pick
      {"zotero_item_key": null, "reason": "explicit_key_not_found: KEY"} — supplied key doesn't exist
      {"zotero_item_key": null, "reason": "zotero_not_configured"}      — creds missing

    Once linked, use the zotero MCP server's `zotero_get_fulltext(item_key=...)`
    tool to read the paper's full text for grounded claim extraction.

    Args:
        id: Literature ID (lit_...).
        project_id: RKA project ID (prj_...) — required per the v2.6
          project-scoping contract. Without it the REST layer's
          `get_scoped_literature_service` falls back to the sentinel
          `proj_default`, which mismatches the literature row's actual
          owning project. `LiteratureService.get(lit_id)` then runs
          `WHERE id=? AND project_id='proj_default'`, returns None, and
          the REST handler raises HTTPException(404, "Literature lit_...
          not found") — a misleading 404 that names the lit_ id even
          though the underlying row is intact. This kwarg threads
          `X-RKA-Project` through `_client(project_id)` so the scoping
          resolves correctly. Empirical regression: introduced in
          commit 6e7a2d6 (Phase-3.4 zotero linker, 2026-05-28) which
          landed AFTER PR #32 (v2.6 contract) without the kwarg.
        zotero_key: Optional explicit Zotero item key (8-char alnum).
          When supplied, bypasses fuzzy matching.
    """
    body = {"zotero_key": zotero_key} if zotero_key else None
    async with _client(project_id) as c:
        r = await c.post(f"/api/literature/{id}/link_zotero", json=body)
        _raise_with_detail(r)
        return r.json()


@tool(category="decision")
async def rka_add_decision(
    question: str,
    phase: str,
    decided_by: DecidedByLiteral,
    options: list[dict] | None = None,
    chosen: str | None = None,
    rationale: str | None = None,
    parent_id: str | None = None,
    related_literature: list[str] | None = None,
    related_journal: list[str] | None = None,
    kind: DecisionKindLiteral = "decision",
    assumptions: list[str] | None = None,
    related_missions: list[str] | None = None,
    tags: list[str] | None = None,
    status: str | None = None,
    *,
    project_id: str,
) -> str:
    """PRIMARY FIELD: question. Add a decision node to the research
    decision tree.

    Args:
        question: The decision question (PRIMARY FIELD — NOT `content`)
        phase: Research phase
        decided_by: pi | brain | executor
        options: List of options [{label, description}]
        chosen: Label of chosen option
        rationale: Why this was chosen
        parent_id: Parent decision ID for tree structure
        related_literature: Literature IDs informing this decision
        related_journal: Journal entry IDs that justify this decision (creates justified_by links)
        kind: research_question | design_choice | decision | operational
        assumptions: List of assumptions this decision rests on (stored as JSON)
        related_missions: Mission IDs related to this decision
        tags: Free-form tags
        status: active | abandoned | superseded | merged | revisit
    """
    # v2.7.0.7 — related_missions/tags/status are now forwarded (previously
    # the create path silently dropped them while the supersede path kept
    # them — an asymmetry that lost provenance + tags on plain creates).
    async with _client(project_id) as c:
        body = {
            "question": question,
            "phase": phase,
            "decided_by": decided_by,
            "options": options,
            "chosen": chosen,
            "rationale": rationale,
            "parent_id": parent_id,
            "related_literature": related_literature,
            "related_journal": related_journal,
            "kind": kind,
            "assumptions": assumptions,
            "related_missions": related_missions,
            "tags": tags,
            "status": status,
        }
        r = await c.post("/api/decisions", json={k: v for k, v in body.items() if v is not None})
        _raise_with_detail(r)
        d = r.json()
        _session.decisions_made.append(d["id"])
        return f"Created decision {d['id']}: {d['question'][:80]}"


@tool(category="decision")
async def rka_update_decision(
    id: str,
    status: str | None = None,
    chosen: str | None = None,
    rationale: str | None = None,
    abandonment_reason: str | None = None,
    kind: str | None = None,
    related_journal: list[str] | None = None,
    parent_id: str | None = None,
    related_literature: list[str] | None = None,
    related_missions: list[str] | None = None,
    phase: str | None = None,
    tags: list[str] | None = None,
    assumptions: list[str] | None = None,
    *,
    project_id: str,
) -> str:
    """Update a decision node.

    Args:
        id: Decision ID
        status: active | abandoned | superseded | merged | revisit
        chosen: Updated chosen option
        rationale: Updated rationale
        abandonment_reason: Why this branch was abandoned
        kind: research_question | design_choice | decision | operational
        related_journal: Journal entry IDs that justify this decision
        parent_id: Parent decision ID for tree structure (set to "" to clear)
        related_literature: Literature IDs informing this decision
        related_missions: Mission IDs related to this decision
        phase: Research phase
        tags: Tags for categorization
        assumptions: List of assumptions this decision rests on (stored as JSON)
    """
    async with _client(project_id) as c:
        body = {
            "status": status,
            "chosen": chosen,
            "rationale": rationale,
            "abandonment_reason": abandonment_reason,
            "kind": kind,
            "related_journal": related_journal,
            "parent_id": parent_id,
            "related_literature": related_literature,
            "related_missions": related_missions,
            "phase": phase,
            "tags": tags,
            "assumptions": assumptions,
        }
        filtered = {k: v for k, v in body.items() if v is not None}
        r = await c.put(f"/api/decisions/{id}", json=filtered)
        _raise_with_detail(r)
        changed = list(filtered.keys())
        return f"Updated decision {id} fields={','.join(changed)}"
