"""Literature models."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ZoteroMatchMethod = Literal[
    "doi",
    "arxiv_id",
    "url",
    "isbn",
    "title_author_year",
    "manual",
    "explicit_key",
    "attachment_title",
]


class LiteratureCreate(BaseModel):
    """Create a new literature entry.

    extra="forbid" defense-in-depth — see Mission C
    (mis_01KR43RX9KY11GAPTPPGK9XSDE) for context.
    """

    model_config = ConfigDict(extra="forbid")

    title: str
    authors: list[str] | None = None
    year: int | None = None
    venue: str | None = None
    doi: str | None = None
    url: str | None = None
    bibtex: str | None = None
    pdf_path: str | None = None
    abstract: str | None = None
    status: Literal["to_read", "reading", "read", "cited", "excluded"] = "to_read"
    key_findings: list[str] | None = None
    methodology_notes: str | None = None
    relevance: str | None = None
    relevance_score: float | None = None
    related_decisions: list[str] | None = None
    added_by: Literal["brain", "executor", "pi", "import", "web_ui"] = "pi"
    notes: str | None = None
    tags: list[str] = Field(default_factory=list)
    zotero_item_key: str | None = None
    zotero_match_method: ZoteroMatchMethod | None = None


class LiteratureUpdate(BaseModel):
    """Partial update for literature.

    extra="forbid": undeclared fields raise 422 instead of silently stripping.
    See mis_01KQJH9MB65AR0GSVPQBT8707X (silent-write-failure fix) for context.
    """

    model_config = ConfigDict(extra="forbid")

    title: str | None = None
    authors: list[str] | None = None
    year: int | None = None
    venue: str | None = None
    doi: str | None = None
    url: str | None = None
    bibtex: str | None = None
    pdf_path: str | None = None
    abstract: str | None = None
    status: Literal["to_read", "reading", "read", "cited", "excluded"] | None = None
    key_findings: list[str] | None = None
    methodology_notes: str | None = None
    relevance: str | None = None
    relevance_score: float | None = None
    related_decisions: list[str] | None = None
    notes: str | None = None
    tags: list[str] | None = None
    zotero_item_key: str | None = None
    zotero_match_method: ZoteroMatchMethod | None = None


class Literature(BaseModel):
    """Full literature record from database."""

    id: str
    project_id: str
    title: str
    authors: list[str] | None = None
    year: int | None = None
    venue: str | None = None
    doi: str | None = None
    url: str | None = None
    bibtex: str | None = None
    pdf_path: str | None = None
    abstract: str | None = None
    status: str
    key_findings: list[str] | None = None
    methodology_notes: str | None = None
    relevance: str | None = None
    relevance_score: float | None = None
    related_decisions: list[str] | None = None
    added_by: str | None = None
    notes: str | None = None
    tags: list[str] = Field(default_factory=list)
    enrichment_status: Literal["pending", "ready", "failed"] = "ready"
    zotero_item_key: str | None = None
    zotero_match_method: ZoteroMatchMethod | None = None
    created_at: str | None = None
    updated_at: str | None = None


class LiteratureDoiConflict(BaseModel):
    """409 body: the DOI is already held by another entry in this project.

    ``detail`` is a sentence, as in every other error body; ``existing_id``
    and ``doi`` let a client open or update the existing entry without
    parsing it. ``doi`` is the DOI as submitted. DOIs match in any spelling:
    letter case and a doi.org, dx.doi.org or doi: prefix are ignored.
    """

    error: Literal["literature_doi_conflict"]
    detail: str
    existing_id: str
    doi: str
