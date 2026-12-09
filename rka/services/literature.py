"""Literature service."""

from __future__ import annotations

import sqlite3

from rka.infra.doi import normalize_doi
from rka.infra.ids import generate_id
from rka.models.literature import Literature, LiteratureCreate, LiteratureUpdate
from rka.services.base import BaseService, _precise_now
from rka.services.jobs import JobQueue


# SQLite names the columns of the violated unique index, not the index, in
# the message. Two unique indexes guard DOIs per project:
# ``idx_literature_project_doi_normalized`` (migration 064) on the normalised
# DOI, and ``idx_literature_project_doi`` (migration 006) on the exact stored
# spelling. The primary key and ``uq_literature_id_project`` report
# ``literature.id`` instead.
_NORMALIZED_DOI_CONFLICT = (
    "UNIQUE constraint failed: literature.project_id, literature.doi_normalized"
)
_EXACT_DOI_CONFLICT = "UNIQUE constraint failed: literature.project_id, literature.doi"


def _doi_conflict_kind(exc: sqlite3.IntegrityError) -> str | None:
    """``"normalized"`` or ``"exact"`` for a DOI index violation, else None."""
    errorname = getattr(exc, "sqlite_errorname", None)
    if errorname is not None and errorname != "SQLITE_CONSTRAINT_UNIQUE":
        return None
    return {_NORMALIZED_DOI_CONFLICT: "normalized", _EXACT_DOI_CONFLICT: "exact"}.get(str(exc))


def _is_doi_conflict(exc: sqlite3.IntegrityError) -> bool:
    """True only for a violation of a per-project unique DOI index."""
    return _doi_conflict_kind(exc) is not None


class LiteratureNotFoundError(ValueError):
    """Raised when a literature entry is absent from the active project scope."""


class LiteratureConflictError(ValueError):
    """Raised when a DOI is already held by another entry in the same project.

    DOIs are compared in their normalised form (``rka.infra.doi``), so a case
    or prefix variant of a held DOI conflicts too (#269). ``doi`` is the
    spelling submitted; ``existing_doi`` is the holder's stored spelling.
    """

    def __init__(
        self,
        *,
        doi: str,
        existing_id: str,
        project_id: str,
        existing_doi: str | None = None,
    ) -> None:
        self.doi = doi
        self.existing_id = existing_id
        self.project_id = project_id
        self.existing_doi = existing_doi if existing_doi is not None else doi
        message = f"DOI {doi!r} is already in this project's library as {existing_id}"
        if self.existing_doi != doi:
            message += f" (stored as {self.existing_doi!r})"
        super().__init__(message + ".")


class LiteratureService(BaseService):
    """Manages literature entries."""

    async def find_doi_holder(
        self,
        doi: str | None,
        *,
        exclude_id: str | None = None,
        include_unassigned: bool = True,
    ) -> dict | None:
        """The entry in this project whose DOI is the same DOI as ``doi``.

        The holder of the normalised DOI comes first. With
        ``include_unassigned``, an entry kept without a normalised DOI because
        it already collided when migration 064 ran (or in an imported pack)
        also counts: it is the same paper, so a new spelling of it must not
        slip in beside it. Returns ``{"id", "doi"}`` or None.
        """
        normalized = normalize_doi(doi)
        if normalized is None:
            return None
        row = await self.db.fetchone(
            """SELECT id, doi FROM literature
               WHERE project_id = ? AND doi_normalized = ? AND id IS NOT ?""",
            [self.project_id, normalized, exclude_id],
        )
        if row is None and include_unassigned:
            row = await self.db.fetchone(
                """SELECT id, doi FROM literature
                   WHERE project_id = ? AND doi_normalized IS NULL AND doi IS NOT NULL
                     AND rka_normalize_doi(doi) = ? AND id IS NOT ?
                   ORDER BY created_at, id LIMIT 1""",
                [self.project_id, normalized, exclude_id],
            )
        return dict(row) if row is not None else None

    def _conflict(self, doi: str, holder: dict) -> LiteratureConflictError:
        return LiteratureConflictError(
            doi=doi,
            existing_id=holder["id"],
            existing_doi=holder["doi"],
            project_id=self.project_id,
        )

    async def _raise_if_held_by_unassigned(
        self, doi: str | None, *, exclude_id: str | None = None
    ) -> None:
        """Refuse a DOI that an entry without a normalised DOI already has.

        The unique index guards every holder of a normalised DOI. An entry
        kept without one (it collided when migration 064 ran, or in an
        imported pack) is outside the index, so it is checked by reading,
        inside the write transaction, before the write. The holder of the
        group, if any, is the entry reported.
        """
        normalized = normalize_doi(doi)
        if normalized is None:
            return
        unassigned = await self.db.fetchone(
            """SELECT 1 FROM literature
               WHERE project_id = ? AND doi_normalized IS NULL AND doi IS NOT NULL
                 AND rka_normalize_doi(doi) = ? AND id IS NOT ?""",
            [self.project_id, normalized, exclude_id],
        )
        if unassigned is not None:
            holder = await self.find_doi_holder(doi, exclude_id=exclude_id)
            raise self._conflict(doi, holder)

    async def _raise_if_doi_conflict(
        self,
        exc: sqlite3.IntegrityError,
        doi: str | None,
        *,
        exclude_id: str | None = None,
    ) -> None:
        """Turn the DOI unique-index violation into ``LiteratureConflictError``.

        Called from inside the write transaction that attempted the INSERT or
        UPDATE, so the holder found here is the row that caused the
        violation. Any other integrity error is left for the caller to
        re-raise unchanged.
        """
        kind = _doi_conflict_kind(exc)
        if doi is None or kind is None:
            return
        if kind == "exact":
            # The same stored spelling, which may normalise to nothing ("",
            # "doi:") or belong to an entry kept without a normalised DOI.
            row = await self.db.fetchone(
                "SELECT id, doi FROM literature WHERE project_id = ? AND doi = ? AND id IS NOT ?",
                [self.project_id, doi, exclude_id],
            )
            holder = dict(row) if row is not None else None
        else:
            holder = await self.find_doi_holder(
                doi, exclude_id=exclude_id, include_unassigned=False
            )
        if holder is None:  # pragma: no cover - the violation names a held DOI
            return
        raise self._conflict(doi, holder) from exc

    def _job_dedupe_key(self, lit_id: str, operation: str) -> str:
        return f"{self.project_id}:literature:{lit_id}:{operation}"

    async def _enqueue_enrichment_jobs(
        self,
        lit_id: str,
        *,
        include_embedding: bool,
    ) -> None:
        if not include_embedding:
            return
        queue = JobQueue(self.db)
        await queue.enqueue(
            "literature_embed",
            project_id=self.project_id,
            entity_type="literature",
            entity_id=lit_id,
            dedupe_key=self._job_dedupe_key(lit_id, "embed"),
            priority=110,
        )

    async def create(self, data: LiteratureCreate, actor: str | None = None) -> Literature:
        """Create a new literature entry."""
        lit_id = generate_id("literature")
        # Source attribution is not the event-actor vocabulary. Only derive
        # system for an imported record when no execution actor was supplied.
        source = self._validate_actor(
            actor if actor is not None else "system" if data.added_by == "import" else data.added_by
        )
        related_decisions = (
            None
            if data.related_decisions is None
            else self._canonical_link_ids(data.related_decisions)
        )

        async with self.db.transaction():
            # The INSERT is the first write of the transaction, so a DOI
            # conflict leaves nothing behind; it is detected here rather than
            # by a preflight read, which a concurrent create could pass too.
            # Only entries the unique index cannot see are read first.
            await self._raise_if_held_by_unassigned(data.doi)
            try:
                await self.db.execute(
                    """INSERT INTO literature
                       (id, title, authors, year, venue, doi, doi_normalized, url, bibtex,
                        pdf_path, abstract, status, key_findings, methodology_notes,
                        relevance, relevance_score, related_decisions, added_by, notes,
                        zotero_item_key, zotero_match_method, project_id)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    [
                        lit_id,
                        data.title,
                        self._json_dumps(data.authors),
                        data.year,
                        data.venue,
                        data.doi,
                        normalize_doi(data.doi),
                        data.url,
                        data.bibtex,
                        data.pdf_path,
                        data.abstract,
                        data.status,
                        self._json_dumps(data.key_findings),
                        data.methodology_notes,
                        data.relevance,
                        data.relevance_score,
                        self._json_dumps(related_decisions),
                        data.added_by,
                        data.notes,
                        data.zotero_item_key,
                        data.zotero_match_method,
                        self.project_id,
                    ],
                )
            except sqlite3.IntegrityError as exc:
                await self._raise_if_doi_conflict(exc, data.doi)
                raise

            if data.tags:
                await self._set_tags("literature", lit_id, data.tags)

            await self._replace_outgoing_links(
                source_type="literature",
                source_id=lit_id,
                link_type="informed_by",
                target_type="decision",
                target_ids=related_decisions,
                created_by=source,
            )
            await self._sync_fts(
                "literature",
                lit_id,
                {
                    "title": data.title,
                    "abstract": data.abstract,
                    "notes": data.notes,
                },
            )
            await self._enqueue_enrichment_jobs(
                lit_id,
                include_embedding=bool(self.embeddings),
            )
            await self.emit_event(
                event_type="literature_added",
                entity_type="literature",
                entity_id=lit_id,
                actor=source,
                summary=f"Added: {data.title[:100]}",
            )
            await self.audit("create", "literature", lit_id, source)
        return await self.get(lit_id)

    async def get(self, lit_id: str) -> Literature | None:
        """Get a single literature entry by ID."""
        row = await self.db.fetchone(
            "SELECT * FROM literature WHERE id = ? AND project_id = ?",
            [lit_id, self.project_id],
        )
        if row is None:
            return None
        return await self._row_to_model(row)

    async def list(
        self,
        status: str | None = None,
        year_min: int | None = None,
        year_max: int | None = None,
        venue: str | None = None,
        query: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[Literature]:
        """List literature with filters."""
        conditions = []
        params = [self.project_id]

        conditions.append("project_id = ?")

        if status:
            conditions.append("status = ?")
            params.append(status)
        if year_min:
            conditions.append("year >= ?")
            params.append(year_min)
        if year_max:
            conditions.append("year <= ?")
            params.append(year_max)
        if venue:
            conditions.append("venue LIKE ?")
            params.append(f"%{venue}%")
        if query:
            conditions.append("(title LIKE ? OR abstract LIKE ?)")
            params.extend([f"%{query}%", f"%{query}%"])

        where = " AND ".join(conditions) if conditions else "1=1"
        params.extend([limit, offset])

        rows = await self.db.fetchall(
            f"SELECT * FROM literature WHERE {where} ORDER BY created_at DESC LIMIT ? OFFSET ?",
            params,
        )
        return [await self._row_to_model(row) for row in rows]

    async def update(
        self, lit_id: str, data: LiteratureUpdate, actor: str = "system"
    ) -> Literature:
        """Update a literature entry."""
        dump = data.model_dump(exclude_none=True)
        tags = dump.pop("tags", None)
        replace_related_decisions = "related_decisions" in dump
        if replace_related_decisions:
            dump["related_decisions"] = self._canonical_link_ids(dump["related_decisions"])

        updates = {}
        for field, value in dump.items():
            if field in ("authors", "key_findings", "related_decisions"):
                updates[field] = self._json_dumps(value)
            else:
                updates[field] = value

        async with self.db.transaction():
            owned = await self.db.fetchone(
                "SELECT id, doi, doi_normalized FROM literature WHERE id = ? AND project_id = ?",
                [lit_id, self.project_id],
            )
            if owned is None:
                raise LiteratureNotFoundError(
                    f"literature {lit_id!r} not found in project {self.project_id}"
                )
            if "doi" in updates:
                await self._assign_normalized_doi(updates, owned)

            if tags is not None:
                await self._set_tags("literature", lit_id, tags)

            if not updates:
                current = await self.get(lit_id)
                if current is None:  # pragma: no cover - protected by write lock
                    raise RuntimeError("literature update target disappeared")
                return current

            updates["updated_at"] = _precise_now()
            set_clause = ", ".join(f"{k} = ?" for k in updates)
            values = list(updates.values()) + [lit_id]
            # Tags written above share this transaction: a DOI conflict here
            # rolls them back with it.
            try:
                cursor = await self.db.execute(
                    f"UPDATE literature SET {set_clause} WHERE id = ? AND project_id = ?",
                    values + [self.project_id],
                )
            except sqlite3.IntegrityError as exc:
                if "doi" in updates:
                    await self._raise_if_doi_conflict(exc, updates["doi"], exclude_id=lit_id)
                raise
            if cursor.rowcount != 1:  # pragma: no cover - protected by write lock
                raise LiteratureNotFoundError(
                    f"literature {lit_id!r} not found in project {self.project_id}"
                )

            if replace_related_decisions:
                await self._replace_outgoing_links(
                    source_type="literature",
                    source_id=lit_id,
                    link_type="informed_by",
                    target_type="decision",
                    target_ids=dump["related_decisions"],
                    created_by=actor,
                )

            if data.status == "cited":
                await self.emit_event(
                    event_type="literature_cited",
                    entity_type="literature",
                    entity_id=lit_id,
                    actor=actor,
                    summary="Literature cited",
                )

            if any(f in updates for f in ("title", "abstract", "notes")):
                row = await self.db.fetchone(
                    "SELECT title, abstract, notes FROM literature WHERE id = ? AND project_id = ?",
                    [lit_id, self.project_id],
                )
                if row:
                    await self._sync_fts("literature", lit_id, dict(row))
                    await self._enqueue_enrichment_jobs(
                        lit_id,
                        include_embedding=bool(self.embeddings),
                    )

            await self.audit(
                "update",
                "literature",
                lit_id,
                actor,
                {"fields": list(updates.keys())},
            )
        return await self.get(lit_id)

    async def _assign_normalized_doi(self, updates: dict, current: dict) -> None:
        """Set ``doi_normalized`` for an update that carries ``doi``.

        Raises ``LiteratureConflictError`` when another entry holds the same
        DOI. Resending the stored spelling unchanged (as a client saving a
        whole form does) is never a conflict: it changes nothing, so an entry
        kept without a normalised DOI by migration 064 stays editable. If that
        entry's group no longer has a holder, it takes the normalised DOI.
        """
        new_doi = updates["doi"]
        normalized = normalize_doi(new_doi)
        if new_doi == current["doi"]:
            if (
                current["doi_normalized"] is None
                and normalized is not None
                and await self.find_doi_holder(
                    new_doi, exclude_id=current["id"], include_unassigned=False
                )
                is None
            ):
                updates["doi_normalized"] = normalized
            return
        # A held DOI is caught by the unique index on the UPDATE itself. A new
        # spelling of the entry's own DOI does not join a collision group it
        # was already part of, so its unassigned siblings are no conflict.
        if normalized is not None and normalized != normalize_doi(current["doi"]):
            await self._raise_if_held_by_unassigned(new_doi, exclude_id=current["id"])
        updates["doi_normalized"] = normalized

    async def _row_to_model(self, row: dict) -> Literature:
        tags = await self._get_tags("literature", row["id"])
        enrichment_status = await self._get_enrichment_status("literature", row["id"])
        return Literature(
            id=row["id"],
            project_id=row["project_id"],
            title=row["title"],
            authors=self._json_loads(row.get("authors")),
            year=row.get("year"),
            venue=row.get("venue"),
            doi=row.get("doi"),
            url=row.get("url"),
            bibtex=row.get("bibtex"),
            pdf_path=row.get("pdf_path"),
            abstract=row.get("abstract"),
            status=row["status"],
            key_findings=self._json_loads(row.get("key_findings")),
            methodology_notes=row.get("methodology_notes"),
            relevance=row.get("relevance"),
            relevance_score=row.get("relevance_score"),
            related_decisions=self._json_loads(row.get("related_decisions")),
            added_by=row.get("added_by"),
            notes=row.get("notes"),
            tags=tags,
            enrichment_status=enrichment_status,
            zotero_item_key=row.get("zotero_item_key"),
            zotero_match_method=row.get("zotero_match_method"),
            created_at=row.get("created_at"),
            updated_at=row.get("updated_at"),
        )

    # ---- Background job handlers ----

    async def process_auto_tag_job(self, lit_id: str) -> dict[str, str | int]:
        """Generate tags for a literature entry when none are present."""
        row = await self.db.fetchone(
            "SELECT title, abstract FROM literature WHERE id = ? AND project_id = ?",
            [lit_id, self.project_id],
        )
        if row is None:
            return {"outcome": "missing"}
        if not self.llm:
            return {"outcome": "skipped", "reason": "llm_disabled"}

        existing_tags = await self._get_tags("literature", lit_id)
        if existing_tags:
            return {"outcome": "skipped", "reason": "tags_present"}

        text_for_tags = f"{row['title']}. {row.get('abstract') or ''}"
        auto_tags = await self._auto_enrich_tags(text_for_tags, existing_tags)
        if not auto_tags:
            return {"outcome": "noop"}

        await self._set_tags("literature", lit_id, auto_tags)
        return {"outcome": "updated", "tag_count": len(auto_tags)}

    async def process_embedding_job(self, lit_id: str) -> dict[str, str | int]:
        """Generate or refresh the literature embedding."""
        row = await self.db.fetchone(
            "SELECT title, abstract FROM literature WHERE id = ? AND project_id = ?",
            [lit_id, self.project_id],
        )
        if row is None:
            return {"outcome": "missing"}
        if not self.embeddings:
            return {"outcome": "skipped", "reason": "embeddings_disabled"}

        from rka.infra.embedding_documents import compose_document

        text = compose_document("literature", row)
        if not text:
            return {"outcome": "skipped", "reason": "empty"}

        await self.embeddings.embed_and_store(
            "literature", lit_id, text, project_id=self.project_id
        )
        return {"outcome": "updated", "char_count": len(text)}
