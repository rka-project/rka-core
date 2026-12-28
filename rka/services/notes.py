"""Journal (notes) service."""

from __future__ import annotations

import hashlib
import json
import logging

from pydantic import TypeAdapter

from rka.infra.ids import generate_id
from rka.models.journal import (
    JournalAttributionCorrection,
    JournalAttributionRevision,
    JournalEntry,
    JournalEntryCreate,
    JournalEntryUpdate,
    JournalRequestId,
    JournalWriteReceipt,
    validate_capture,
)
from rka.services.base import BaseService, EntityLinkValidationError, _now
from rka.services.lifecycle import invalidate_entry_dependents
from rka.services.jobs import JobQueue

logger = logging.getLogger(__name__)


class NoteNotFoundError(ValueError):
    """Raised when a journal entry is absent from the active project scope."""


class JournalAttributionError(ValueError):
    """Invalid or unguarded journal attribution write."""


class JournalAttributionConflict(JournalAttributionError):
    """A stale revision or a reused request ID with different intent."""


class JournalWriteConflict(ValueError):
    """A request ID or an already replaced predecessor conflicts with this write."""


class NoteService(BaseService):
    """Manages research journal entries."""

    def _job_dedupe_key(self, entry_id: str, operation: str) -> str:
        return f"{self.project_id}:journal:{entry_id}:{operation}"

    async def _enqueue_enrichment_jobs(
        self,
        entry_id: str,
        *,
        include_embedding: bool,
    ) -> None:
        if not include_embedding:
            return
        queue = JobQueue(self.db)
        await queue.enqueue(
            "note_embed",
            project_id=self.project_id,
            entity_type="journal",
            entity_id=entry_id,
            dedupe_key=self._job_dedupe_key(entry_id, "embed"),
            priority=110,
        )

    async def create(self, data: JournalEntryCreate, actor: str | None = None) -> JournalEntry:
        """Create atomically; keyed retries replay the original creation snapshot."""
        data = JournalEntryCreate.model_validate(data.model_dump())
        entry_id = generate_id("journal")
        # An import executor is not the author of the supplied note. Keep
        # source/verbatim attribution intact and use actor only for execution
        # provenance (events, audit and graph links).
        source = data.source
        actor_val = self._validate_actor(actor if actor is not None else source)
        # Hash validated intent, including defaults, exact text and actor. Do
        # not trim text or infer equivalence from content alone. Key ordering
        # is canonical; list ordering/null versus [] remain caller intent.
        request_hash = (
            hashlib.sha256(
                json.dumps(
                    {
                        "version": "journal-create-v1",
                        "project_id": self.project_id,
                        "actor": actor_val,
                        "payload": data.model_dump(exclude={"request_id"}),
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()
            if data.request_id is not None
            else None
        )
        related_decisions = (
            None
            if data.related_decisions is None
            else self._canonical_link_ids(data.related_decisions)
        )
        related_literature = (
            None
            if data.related_literature is None
            else self._canonical_link_ids(data.related_literature)
        )

        async with self.db.transaction():
            if data.request_id is not None:
                previous = await self.write_receipt(data.request_id)
                if previous is not None:
                    if previous.request_hash != request_hash:
                        raise JournalWriteConflict(
                            "request_id already used with different creation data"
                        )
                    return previous.entry
            if data.supersedes is not None:
                if data.status != "active" or data.confidence in {"retracted", "superseded"}:
                    raise JournalWriteConflict("only an active entry can replace a journal entry")
                predecessor = await self.db.fetchone(
                    "SELECT status, confidence, superseded_by, pinned FROM journal "
                    "WHERE id = ? AND project_id = ?",
                    [data.supersedes, self.project_id],
                )
                if predecessor is None:
                    raise EntityLinkValidationError("predecessor not found in this project")
                if predecessor["superseded_by"]:
                    raise JournalWriteConflict("journal entry already has a replacement")
            await self.db.execute(
                """INSERT INTO journal
                   (id, type, content, summary, source, phase, verbatim_input, capture_mode,
                    related_decisions, related_literature, related_mission,
                    supersedes, confidence, importance, status, pinned, project_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    entry_id,
                    data.type,
                    data.content,
                    data.summary,
                    source,
                    data.phase,
                    data.verbatim_input,
                    data.capture_mode,
                    self._json_dumps(related_decisions),
                    self._json_dumps(related_literature),
                    data.related_mission,
                    data.supersedes,
                    data.confidence,
                    data.importance,
                    data.status,
                    int(data.pinned),
                    self.project_id,
                ],
            )

            # If superseding another entry, update the back-reference.
            if data.supersedes:
                # `status` is what list() filters on for hide_superseded
                # (see the `status != 'superseded'` condition below); setting
                # only `confidence` meant the flag never hid anything. 26
                # superseded entries were live, 0 of them filterable.
                # `decisions.py` has always set status here.
                now = _now()
                await self.db.execute(
                    "UPDATE journal SET superseded_by = ?, confidence = 'superseded', "
                    "status = 'superseded', pinned = 0, updated_at = ? "
                    "WHERE id = ? AND project_id = ?",
                    [entry_id, now, data.supersedes, self.project_id],
                )
                await invalidate_entry_dependents(self.db, self.project_id, {data.supersedes}, now)
                await self.audit(
                    "update",
                    "journal",
                    data.supersedes,
                    actor_val,
                    {
                        "action": "supersede_note",
                        "before": dict(predecessor),
                        "after": {
                            "status": "superseded",
                            "confidence": "superseded",
                            "pinned": 0,
                            "superseded_by": entry_id,
                        },
                    },
                )

            # Save user-provided tags immediately; auto-tags are deferred.
            if data.tags:
                await self._set_tags("journal", entry_id, data.tags)

            await self._replace_outgoing_links(
                source_type="journal",
                source_id=entry_id,
                link_type="references",
                target_type="decision",
                target_ids=related_decisions,
                created_by=actor_val,
            )
            await self._replace_outgoing_links(
                source_type="journal",
                source_id=entry_id,
                link_type="cites",
                target_type="literature",
                target_ids=related_literature,
                created_by=actor_val,
            )
            await self._replace_incoming_links(
                target_type="journal",
                target_id=entry_id,
                link_type="produced",
                source_type="mission",
                source_ids=[data.related_mission] if data.related_mission else [],
                created_by=actor_val,
            )

            # Materialize supersession for graph-only traversal surfaces.
            if data.supersedes:
                await self.add_link(
                    "journal",
                    entry_id,
                    "supersedes",
                    "journal",
                    data.supersedes,
                    created_by=actor_val,
                )

            # Sync cheap deterministic FTS now; enrichment is queued.
            # `summary` is the condensed restatement — the text most likely
            # to be searched for. Passing "" here left it unsearchable until
            # someone edited the entry or ran a reindex; update() has always
            # passed the real row.
            await self._sync_fts(
                "journal",
                entry_id,
                {"content": data.content, "summary": data.summary or ""},
            )
            await self._enqueue_enrichment_jobs(
                entry_id,
                include_embedding=bool(self.embeddings),
            )

            event_type_map = {
                "note": "finding_recorded",
                "log": "finding_recorded",
                "directive": "pi_instruction",
                "finding": "finding_recorded",
                "insight": "insight_recorded",
                "pi_instruction": "pi_instruction",
            }
            event_type = event_type_map.get(data.type, "finding_recorded")
            await self.emit_event(
                event_type=event_type,
                entity_type="journal",
                entity_id=entry_id,
                actor=actor_val,
                summary=f"{data.type}: {data.content[:100]}",
                phase=data.phase,
            )
            await self.audit("create", "journal", entry_id, actor_val)

            # Hook failures remain non-fatal, but their successful writes now
            # share the journal aggregate's transaction.
            try:
                from rka.services.hook_dispatcher import HookDispatcher

                await HookDispatcher(self.db).fire(
                    event="post_journal_create",
                    payload={
                        "entry_id": entry_id,
                        "type": data.type,
                        "importance": data.importance,
                        "tags": list(data.tags or []),
                        "source": source,
                    },
                    project_id=self.project_id,
                )
            except Exception as exc:  # extra defense-in-depth
                logger.warning("post_journal_create hook fire failed: %s", exc)

            # Snapshot and receipt share the aggregate transaction. A later
            # edit, failed response or retry must not change this acknowledgement.
            result = await self.get(entry_id)
            if data.request_id is not None:
                await self.db.execute(
                    """INSERT INTO journal_write_receipts
                       (project_id, request_id, journal_id, hash_version, request_hash,
                        content_sha256, verbatim_input_sha256, actor, entry_json)
                       VALUES (?, ?, ?, 'journal-create-v1', ?, ?, ?, ?, ?)""",
                    [
                        self.project_id,
                        data.request_id,
                        entry_id,
                        request_hash,
                        hashlib.sha256(data.content.encode("utf-8")).hexdigest(),
                        (
                            hashlib.sha256(data.verbatim_input.encode("utf-8")).hexdigest()
                            if data.verbatim_input is not None
                            else None
                        ),
                        actor_val,
                        result.model_dump_json(),
                    ],
                )
        return result

    async def write_receipt(self, request_id: str) -> JournalWriteReceipt | None:
        """Read a committed creation snapshot in this project, not live note state.

        No receipt means no visible acknowledgement, not proof that another
        request cannot still be in flight. Retry only with the same key/intent.
        """
        request_id = TypeAdapter(JournalRequestId).validate_python(request_id)
        row = await self.db.fetchone(
            "SELECT * FROM journal_write_receipts WHERE project_id = ? AND request_id = ?",
            [self.project_id, request_id],
        )
        if row is None:
            return None
        return JournalWriteReceipt(
            **{key: value for key, value in row.items() if key != "entry_json"},
            entry=JournalEntry.model_validate_json(row["entry_json"]),
        )

    async def get(self, entry_id: str) -> JournalEntry | None:
        """Get a single journal entry by ID."""
        row = await self.db.fetchone(
            "SELECT * FROM journal WHERE id = ? AND project_id = ?",
            [entry_id, self.project_id],
        )
        if row is None:
            return None
        return await self._row_to_model(row)

    async def list(
        self,
        type: str | None = None,
        phase: str | None = None,
        confidence: str | None = None,
        importance: str | None = None,
        source: str | None = None,
        status: str | None = None,
        since: str | None = None,
        hide_superseded: bool = True,
        limit: int = 50,
        offset: int = 0,
        tags: list[str] | None = None,
    ) -> list[JournalEntry]:
        """List journal entries with filters.

        ``tags`` narrows to entries that carry every requested tag.
        """
        conditions = []
        params = [self.project_id]

        conditions.append("project_id = ?")

        if type:
            conditions.append("type = ?")
            params.append(type)
        if phase:
            conditions.append("phase = ?")
            params.append(phase)
        if confidence:
            conditions.append("confidence = ?")
            params.append(confidence)
        if importance:
            conditions.append("importance = ?")
            params.append(importance)
        if source:
            conditions.append("source = ?")
            params.append(source)
        if status:
            conditions.append("status = ?")
            params.append(status)
        if since:
            conditions.append("created_at >= ?")
            params.append(since)
        history = {"retracted", "superseded"}
        if hide_superseded and status not in history and confidence not in history:
            conditions.append("status != 'superseded'")
            conditions.append(
                "status != 'retracted' AND confidence NOT IN ('superseded', 'retracted') AND superseded_by IS NULL"
            )
        for tag in tags or []:
            conditions.append(
                "EXISTS (SELECT 1 FROM tags t WHERE t.entity_type = 'journal'"
                " AND t.entity_id = journal.id AND t.project_id = ? AND t.tag = ?)"
            )
            params.extend([self.project_id, tag])

        where = " AND ".join(conditions) if conditions else "1=1"
        params.extend([limit, offset])

        rows = await self.db.fetchall(
            f"SELECT * FROM journal WHERE {where} ORDER BY created_at DESC LIMIT ? OFFSET ?",
            params,
        )
        return [await self._row_to_model(row) for row in rows]

    async def update(
        self,
        entry_id: str,
        data: JournalEntryUpdate,
        *,
        actor: str | None = None,
    ) -> JournalEntry:
        """Update a journal entry."""
        # Execution provenance is not asserted authorship (source), nor an
        # authentication result. Keep omitted legacy actors explicitly marked.
        actor_val = self._validate_actor("system" if actor is None else actor)
        dump = data.model_dump(exclude_none=True)
        if {"source", "verbatim_input", "capture_mode"}.intersection(dump):
            raise JournalAttributionError(
                "source/verbatim_input require correct_note_attribution with "
                "expected_revision, request_id, actor and reason"
            )
        tags = dump.pop("tags", None)
        replace_related_decisions = "related_decisions" in dump
        replace_related_literature = "related_literature" in dump
        replace_related_mission = "related_mission" in dump
        if replace_related_decisions:
            dump["related_decisions"] = self._canonical_link_ids(dump["related_decisions"])
        if replace_related_literature:
            dump["related_literature"] = self._canonical_link_ids(dump["related_literature"])

        updates = {}
        for field, value in dump.items():
            if field in ("related_decisions", "related_literature"):
                updates[field] = self._json_dumps(value)
            else:
                updates[field] = value

        async with self.db.transaction():
            owned = await self.db.fetchone(
                "SELECT * FROM journal WHERE id = ? AND project_id = ?",
                [entry_id, self.project_id],
            )
            if owned is None:
                raise NoteNotFoundError(
                    f"journal entry {entry_id!r} not found in project {self.project_id}"
                )

            before = {field: owned.get(field) for field in updates}
            if tags is not None:
                before["tags"] = sorted(await self._get_tags("journal", entry_id))
                await self._set_tags("journal", entry_id, tags)

            if not updates and tags is None:
                current = await self.get(entry_id)
                if current is None:  # pragma: no cover - protected by write lock
                    raise RuntimeError("journal update target disappeared")
                return current

            updates["updated_at"] = _now()
            set_clause = ", ".join(f"{k} = ?" for k in updates)
            values = list(updates.values()) + [entry_id]
            cursor = await self.db.execute(
                f"UPDATE journal SET {set_clause} WHERE id = ? AND project_id = ?",
                values + [self.project_id],
            )
            if cursor.rowcount != 1:  # pragma: no cover - protected by write lock
                raise NoteNotFoundError(
                    f"journal entry {entry_id!r} not found in project {self.project_id}"
                )

            if replace_related_decisions:
                await self._replace_outgoing_links(
                    source_type="journal",
                    source_id=entry_id,
                    link_type="references",
                    target_type="decision",
                    target_ids=dump["related_decisions"],
                    created_by=actor_val,
                )
            if replace_related_literature:
                await self._replace_outgoing_links(
                    source_type="journal",
                    source_id=entry_id,
                    link_type="cites",
                    target_type="literature",
                    target_ids=dump["related_literature"],
                    created_by=actor_val,
                )
            if replace_related_mission:
                await self._replace_incoming_links(
                    target_type="journal",
                    target_id=entry_id,
                    link_type="produced",
                    source_type="mission",
                    source_ids=[data.related_mission] if data.related_mission else [],
                    created_by=actor_val,
                )

            # Re-sync FTS on content changes; defer embedding to job queue.
            if "content" in updates or "summary" in updates:
                row = await self.db.fetchone(
                    "SELECT content, summary FROM journal WHERE id = ? AND project_id = ?",
                    [entry_id, self.project_id],
                )
                if row:
                    await self._sync_fts("journal", entry_id, dict(row))
                    if self.embeddings:
                        queue = JobQueue(self.db)
                        await queue.enqueue(
                            "note_embed",
                            project_id=self.project_id,
                            entity_type="journal",
                            entity_id=entry_id,
                            dedupe_key=self._job_dedupe_key(entry_id, "embed"),
                            priority=110,
                        )

            after = {field: updates[field] for field in before if field != "tags"}
            if any(
                field in before and before[field] != after[field]
                for field in ("content", "status", "confidence", "superseded_by")
            ):
                await invalidate_entry_dependents(
                    self.db, self.project_id, {entry_id}, updates["updated_at"]
                )
            if tags is not None:
                after["tags"] = sorted(await self._get_tags("journal", entry_id))
            fields = list(updates)
            if tags is not None:
                fields.append("tags")
            await self.audit(
                "update",
                "journal",
                entry_id,
                actor_val,
                {
                    "fields": fields,
                    "before": before,
                    "after": after,
                    "actor_basis": "legacy_default" if actor is None else "caller_asserted",
                },
            )
            # Return this mutation's read-back, not a later concurrent update.
            result = await self.get(entry_id)
            if result is None:  # pragma: no cover - protected by write lock
                raise RuntimeError("journal update target disappeared")
            return result

    async def correct_attribution(
        self,
        entry_id: str,
        data: JournalAttributionCorrection,
    ) -> JournalAttributionRevision:
        # Revalidate even for internal callers using model_construct/model_copy.
        data = JournalAttributionCorrection.model_validate(data.model_dump())
        async with self.db.transaction():
            current = await self.db.fetchone(
                "SELECT * FROM journal WHERE id = ? AND project_id = ?",
                [entry_id, self.project_id],
            )
            if current is None:
                raise NoteNotFoundError(f"journal entry {entry_id!r} not found")
            previous = await self.db.fetchone(
                "SELECT * FROM journal_attribution_revisions "
                "WHERE project_id = ? AND journal_id = ? AND request_id = ?",
                [self.project_id, entry_id, data.request_id],
            )
            if previous is not None:
                intent = {
                    "expected_revision": data.expected_revision,
                    "actor": data.actor,
                    "reason": data.reason,
                    "after_source": data.source,
                    "after_verbatim_input": data.verbatim_input,
                    "after_capture_mode": data.capture_mode or previous["before_capture_mode"],
                }
                if any(previous[key] != value for key, value in intent.items()):
                    raise JournalAttributionConflict(
                        "request_id already used with different correction data"
                    )
                return JournalAttributionRevision.model_validate(previous)
            if current["attribution_revision"] != data.expected_revision:
                raise JournalAttributionConflict(
                    f"attribution revision conflict: expected {data.expected_revision}, "
                    f"current {current['attribution_revision']}; re-read before correcting"
                )
            capture_mode = data.capture_mode or current["capture_mode"]
            try:
                validate_capture(capture_mode, data.source, data.verbatim_input)
            except ValueError as exc:
                raise JournalAttributionError(str(exc)) from exc
            if (
                current["source"] == data.source
                and current["verbatim_input"] == data.verbatim_input
                and current["capture_mode"] == capture_mode
            ):
                raise JournalAttributionError(
                    "attribution correction must change source, original or capture mode"
                )
            revision = data.expected_revision + 1
            revision_id = generate_id("journal_attribution_revision")
            await self.db.execute(
                """INSERT INTO journal_attribution_revisions
                   (id, project_id, journal_id, revision, expected_revision,
                    request_id, actor, actor_basis, reason, before_source,
                    before_verbatim_input, after_source, after_verbatim_input,
                    before_capture_mode, after_capture_mode)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'caller_asserted', ?, ?, ?, ?, ?, ?, ?)""",
                [
                    revision_id,
                    self.project_id,
                    entry_id,
                    revision,
                    data.expected_revision,
                    data.request_id,
                    data.actor,
                    data.reason,
                    current["source"],
                    current["verbatim_input"],
                    data.source,
                    data.verbatim_input,
                    current["capture_mode"],
                    capture_mode,
                ],
            )
            await self.db.execute(
                """UPDATE journal SET source = ?, verbatim_input = ?,
                          attribution_revision = ?, updated_at = ?, capture_mode = ?
                   WHERE id = ? AND project_id = ?""",
                [
                    data.source,
                    data.verbatim_input,
                    revision,
                    _now(),
                    capture_mode,
                    entry_id,
                    self.project_id,
                ],
            )
            await self.audit(
                "update",
                "journal",
                entry_id,
                data.actor,
                {
                    "fields": ["source", "verbatim_input", "capture_mode", "attribution_revision"],
                    "before": {
                        "source": current["source"],
                        "verbatim_input": current["verbatim_input"],
                        "capture_mode": current["capture_mode"],
                    },
                    "after": {
                        "source": data.source,
                        "verbatim_input": data.verbatim_input,
                        "capture_mode": capture_mode,
                    },
                    "actor_basis": "caller_asserted",
                    "reason": data.reason,
                    "attribution_revision": revision,
                    "correction_id": revision_id,
                },
            )
            result = await self.db.fetchone(
                "SELECT * FROM journal_attribution_revisions WHERE id = ? AND project_id = ?",
                [revision_id, self.project_id],
            )
            return JournalAttributionRevision.model_validate(result)

    async def attribution_history(
        self,
        entry_id: str,
        *,
        after_revision: int = 0,
        limit: int = 50,
    ) -> list[JournalAttributionRevision]:
        if after_revision < 0 or not 1 <= limit <= 200:
            raise JournalAttributionError("after_revision must be >= 0 and limit must be 1..200")
        async with self.db.transaction(write=False):
            if (
                await self.db.fetchone(
                    "SELECT id FROM journal WHERE id = ? AND project_id = ?",
                    [entry_id, self.project_id],
                )
                is None
            ):
                raise NoteNotFoundError(f"journal entry {entry_id!r} not found")
            rows = await self.db.fetchall(
                "SELECT * FROM journal_attribution_revisions "
                "WHERE project_id = ? AND journal_id = ? AND revision > ? "
                "ORDER BY revision LIMIT ?",
                [self.project_id, entry_id, after_revision, limit],
            )
            return [JournalAttributionRevision.model_validate(row) for row in rows]

    async def _row_to_model(self, row: dict) -> JournalEntry:
        tags = await self._get_tags("journal", row["id"])
        enrichment_status = await self._get_enrichment_status("journal", row["id"])
        return JournalEntry(
            id=row["id"],
            project_id=row["project_id"],
            type=row["type"],
            content=row["content"],
            summary=row.get("summary"),
            source=row["source"],
            attribution_revision=row.get("attribution_revision", 0),
            capture_mode=row.get("capture_mode", "unknown"),
            phase=row.get("phase"),
            verbatim_input=row.get("verbatim_input"),
            related_decisions=self._json_loads(row.get("related_decisions")),
            related_literature=self._json_loads(row.get("related_literature")),
            related_mission=row.get("related_mission"),
            supersedes=row.get("supersedes"),
            superseded_by=row.get("superseded_by"),
            confidence=row["confidence"],
            importance=row["importance"],
            status=row.get("status", "active"),
            pinned=bool(row.get("pinned", 0)),
            tags=tags,
            enrichment_status=enrichment_status,
            created_at=row.get("created_at"),
            updated_at=row.get("updated_at"),
        )

    # ---- Background job handlers ----

    async def process_auto_tag_job(self, entry_id: str) -> dict[str, str | int]:
        """Generate tags for a journal entry when none are present."""
        row = await self.db.fetchone(
            "SELECT content FROM journal WHERE id = ? AND project_id = ?",
            [entry_id, self.project_id],
        )
        if row is None:
            return {"outcome": "missing"}
        if not self.llm:
            return {"outcome": "skipped", "reason": "llm_disabled"}

        existing_tags = await self._get_tags("journal", entry_id)
        if existing_tags:
            return {"outcome": "skipped", "reason": "tags_present"}

        auto_tags = await self._auto_enrich_tags(row["content"], existing_tags)
        if not auto_tags:
            return {"outcome": "noop"}

        await self._set_tags("journal", entry_id, auto_tags)
        return {"outcome": "updated", "tag_count": len(auto_tags)}

    async def process_auto_link_job(self, entry_id: str) -> dict[str, str | int]:
        """Infer entity links for a journal entry via LLM."""
        row = await self.db.fetchone(
            "SELECT content, type, source, related_decisions, related_literature, related_mission "
            "FROM journal WHERE id = ? AND project_id = ?",
            [entry_id, self.project_id],
        )
        if row is None:
            return {"outcome": "missing"}
        if not self.llm:
            return {"outcome": "skipped", "reason": "llm_disabled"}

        links = await self._auto_link(row["content"], row["type"])
        if not links:
            return {"outcome": "noop"}

        link_updates: dict = {}
        if links.related_decision_ids:
            link_updates["related_decisions"] = self._json_dumps(links.related_decision_ids)
        if links.related_literature_ids:
            link_updates["related_literature"] = self._json_dumps(links.related_literature_ids)
        if links.related_mission_id:
            link_updates["related_mission"] = links.related_mission_id
        if links.suggested_type and links.suggested_type != row["type"]:
            link_updates["type"] = links.suggested_type

        source = row.get("source") or "system"
        async with self.db.transaction():
            if link_updates:
                set_clause = ", ".join(f"{k} = ?" for k in link_updates)
                await self.db.execute(
                    f"UPDATE journal SET {set_clause} WHERE id = ? AND project_id = ?",
                    list(link_updates.values()) + [entry_id, self.project_id],
                )

            final_row = await self.db.fetchone(
                "SELECT related_decisions, related_literature, related_mission "
                "FROM journal WHERE id = ? AND project_id = ?",
                [entry_id, self.project_id],
            )
            if final_row:
                await self._replace_outgoing_links(
                    source_type="journal",
                    source_id=entry_id,
                    link_type="references",
                    target_type="decision",
                    target_ids=self._json_loads(
                        final_row.get("related_decisions"),
                        [],
                    ),
                    created_by=source,
                )
                await self._replace_outgoing_links(
                    source_type="journal",
                    source_id=entry_id,
                    link_type="cites",
                    target_type="literature",
                    target_ids=self._json_loads(
                        final_row.get("related_literature"),
                        [],
                    ),
                    created_by=source,
                )
                await self._replace_incoming_links(
                    target_type="journal",
                    target_id=entry_id,
                    link_type="produced",
                    source_type="mission",
                    source_ids=(
                        [final_row["related_mission"]] if final_row.get("related_mission") else []
                    ),
                    created_by=source,
                )

        link_count = len(link_updates)
        return {"outcome": "updated" if link_count else "noop", "link_count": link_count}

    async def process_auto_summarize_job(self, entry_id: str) -> dict[str, str | int]:
        """Generate a one-line summary for a journal entry via LLM."""
        row = await self.db.fetchone(
            "SELECT content FROM journal WHERE id = ? AND project_id = ?",
            [entry_id, self.project_id],
        )
        if row is None:
            return {"outcome": "missing"}
        if not self.llm:
            return {"outcome": "skipped", "reason": "llm_disabled"}

        summary = await self._auto_summarize(row["content"])
        if not summary:
            return {"outcome": "noop"}

        async with self.db.transaction():
            await self.db.execute(
                "UPDATE journal SET summary = ? WHERE id = ? AND project_id = ?",
                [summary, entry_id, self.project_id],
            )

            # Keep the source mutation and its searchable projection in one
            # managed unit. The LLM call above remains outside the transaction.
            await self._sync_fts(
                "journal",
                entry_id,
                {
                    "content": row["content"],
                    "summary": summary,
                },
            )

        return {"outcome": "updated", "summary_len": len(summary)}

    async def process_embedding_job(self, entry_id: str) -> dict[str, str | int]:
        """Generate or refresh the journal entry embedding."""
        row = await self.db.fetchone(
            "SELECT content, summary FROM journal WHERE id = ? AND project_id = ?",
            [entry_id, self.project_id],
        )
        if row is None:
            return {"outcome": "missing"}
        if not self.embeddings:
            return {"outcome": "skipped", "reason": "embeddings_disabled"}

        from rka.infra.embedding_documents import compose_document

        text = compose_document("journal", row)
        if not text:
            return {"outcome": "skipped", "reason": "empty"}

        await self.embeddings.embed_and_store("journal", entry_id, text, project_id=self.project_id)
        return {"outcome": "updated", "char_count": len(text)}
