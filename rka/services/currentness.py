"""Shared lightweight currency projections and review SQL (trusted constants)."""

from datetime import datetime, timezone

from rka.services.entity_resolver import _currentness

RESOLUTION_FIELDS = (
    "staleness_reviewed_at",
    "staleness_verdict",
    "staleness_resolution",
    "staleness_resolution_journal_id",
    "staleness_resolved_by",
)
CURRENCY_COLUMNS = {
    "decision": ("status", "superseded_by"),
    "journal": ("status", "confidence", "superseded_by"),
    "claim": ("stale", "staleness", "staleness_verdict", "valid_from", "valid_until"),
    "cluster": ("needs_reprocessing", "staleness", "staleness_verdict", "synthesis_valid_until"),
    "mission": ("status",),
    "literature": ("status",),
    "checkpoint": ("status",),
    "review": ("status",),
}


def currentness(record):
    return _currentness(record, as_of=datetime.now(timezone.utc))


async def handover_activity(db, project_id):
    """Compare active entry points with newer recorded work in this project.

    This is a review prompt. Timestamps cannot establish which instructions
    are relevant or which research claims still hold.
    """
    newest = await db.fetchone(
        """SELECT id, recorded_at FROM (
             SELECT id, COALESCE(updated_at, created_at) AS recorded_at
             FROM journal
             WHERE project_id=? AND status='active' AND type IN ('log', 'directive')
               AND confidence NOT IN ('superseded', 'retracted') AND superseded_by IS NULL
             UNION ALL
             SELECT id, COALESCE(updated_at, created_at) FROM decisions
             WHERE project_id=? AND status='active' AND superseded_by IS NULL
           ) WHERE julianday(recorded_at) IS NOT NULL
           ORDER BY julianday(recorded_at) DESC, id DESC LIMIT 1""",
        [project_id, project_id],
    )
    if newest is None:
        return None
    at = newest["recorded_at"]
    status = await db.fetchone(
        """SELECT updated_at FROM project_states
           WHERE project_id=? AND julianday(updated_at) < julianday(?)
             AND (trim(COALESCE(summary,'')) != '' OR trim(COALESCE(blockers,'')) != '')""",
        [project_id, at],
    )
    pins = await db.fetchall(
        """SELECT id FROM journal WHERE project_id=? AND status='active' AND pinned=1
           AND confidence NOT IN ('superseded','retracted') AND superseded_by IS NULL
           AND julianday(COALESCE(updated_at, created_at)) < julianday(?)
           ORDER BY julianday(COALESCE(updated_at, created_at)), id LIMIT 51""",
        [project_id, at],
    )
    if not status and not pins:
        return None
    return {
        "latest_activity_at": at,
        "latest_activity_id": newest["id"],
        "status_updated_at": status["updated_at"] if status else None,
        "earlier_pinned_ids": [row["id"] for row in pins[:50]],
        "more_pins": len(pins) > 50,
    }


def review_projection(record):
    return {
        **{field: record.get(field) for field in RESOLUTION_FIELDS},
        "staleness": record.get("staleness", "green"),
        "stale_reason": record.get("stale_reason"),
        "currentness": currentness(record),
    }


def pending_review_sql(entity_type, alias=""):
    """Only internal callers provide the fixed entity type/SQL alias."""
    prefix = f"{alias}." if alias else ""
    hard = "stale" if entity_type == "claim" else "needs_reprocessing"
    return (
        f"{prefix}staleness_reviewed_at IS NULL AND "
        f"({prefix}staleness IN ('yellow', 'red') OR {prefix}{hard} = 1)"
    )
