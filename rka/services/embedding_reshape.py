"""Drop + recreate vec_* virtual tables at a config-driven dim.

v2.5.5 (`mis_01KS1RFNM2T1HTB077G507T1FR`) generalizes the v2.5.x
claims-only pattern to all six vec_* tables — Bug 1 of the
embedding-dim-mismatch cluster. The v2.4-era `reshape_vec_claims*` and
`current_vec_claims_dim` symbols stay as thin wrappers so the existing
boot + test surface remains stable.

Two calling sites:

  1. **App startup** (`rka/api/app.py`): after
     `Database.initialize_phase2_schema()`, the configured embedding dim
     is compared against each vec_* table; any mismatch triggers a
     drop+recreate at the configured dim plus a pending-flag flip so
     backfill can pick the work up on next PUT.

  2. **PUT /api/config/embedding** (`rka/api/routes/config.py`): when
     the backend/model/dim signature changes, every vec_* table is
     reshape-checked before the BackfillService kicks off.

Pending-signal per entity type:

  - `claim` keeps the v2.4 `claims.embedding_pending` flag — existing
    tests + backfill cursor depend on it.
  - the other six (`journal | decision | literature | mission |
    artifact | figure`) use the `embedding_metadata`-absence signal: reshape
    DELETEs metadata rows for that entity_type so v2.5.5's 3-tuple
    `needs_reembed` (model_name + dimensions + content_hash) returns
    True until backfill repopulates them.

Pre-flight backup is the responsibility of
`EmbeddingConfigService.save_config()` — it copies the prior
`embedding_config.json` to `embedding_config.backup.json` on every
save, so by the time PUT calls reshape the backup already exists.
"""

from __future__ import annotations

import logging
import re
from typing import Any

logger = logging.getLogger(__name__)


_VEC_DIM_RX = re.compile(r"embedding\s+float\[(\d+)\]", re.IGNORECASE)


# vec_table → ((entity_type, entity_table), ...). Most vec tables hold one
# entity type. vec_artifacts is intentionally shared by artifacts and figures,
# so every lifecycle operation must account for both.
_TABLE_TO_ENTITIES: dict[str, tuple[tuple[str, str], ...]] = {
    "vec_claims": (("claim", "claims"),),
    "vec_journal": (("journal", "journal"),),
    "vec_decisions": (("decision", "decisions"),),
    "vec_literature": (("literature", "literature"),),
    "vec_missions": (("mission", "missions"),),
    "vec_artifacts": (("artifact", "artifacts"), ("figure", "figures")),
}

_VEC_TABLE_NAMES: tuple[str, ...] = tuple(_TABLE_TO_ENTITIES.keys())
_ORPHAN_PROJECT_ID = "__orphan__"
_ORPHAN_ENTITY_TYPE = "__orphan__"
_PROJECT_FILTER_UPGRADE_NAME = "053_vec_project_filters_v1"


# ---------------------------------------------------------------------------
# Dim inspection
# ---------------------------------------------------------------------------


async def current_vec_table_dim(db: Any, table_name: str) -> int | None:
    """Inspect sqlite_master to find `table_name`'s current dim, or None.

    Returns None when sqlite-vec isn't loaded, the table doesn't exist,
    or its CREATE SQL doesn't carry a parseable `embedding float[N]`
    column (defensive — every vec0 table this codebase creates does).
    """
    if not getattr(db, "vec_available", False):
        return None
    row = await db.fetchone("SELECT sql FROM sqlite_master WHERE name = ?", [table_name])
    if not row:
        return None
    sql = row["sql"] or ""
    match = _VEC_DIM_RX.search(sql)
    if not match:
        return None
    return int(match.group(1))


async def current_vec_claims_dim(db: Any) -> int | None:
    """Backward-compat thin wrapper for the v2.4 single-table surface."""
    return await current_vec_table_dim(db, "vec_claims")


async def _vec_table_sql(db: Any, table_name: str) -> str:
    row = await db.fetchone("SELECT sql FROM sqlite_master WHERE name = ?", [table_name])
    return str((row or {}).get("sql") or "")


def _has_text_column(sql: str, column: str) -> bool:
    normalized = " ".join(sql.lower().split())
    return bool(
        re.search(
            rf"(?:\(|,\s*){re.escape(column.lower())}\s+text(?:\s+partition\s+key)?\s*(?:,|\))",
            normalized,
        )
    )


def _has_metadata_filter(sql: str, column: str) -> bool:
    """Return True for ordinary sqlite-vec metadata, not a partition key.

    Project ids are sparse in RKA. sqlite-vec partition keys allocate at least
    one full vector chunk per distinct value, which expanded an 18-project,
    2560-d production copy from 187 MB to 912 MB. Ordinary metadata columns
    still participate in the vec0 KNN WHERE clause before ``k`` without
    over-sharding the index.
    """
    normalized = " ".join(sql.lower().split())
    return bool(
        re.search(
            rf"(?:\(|,\s*){re.escape(column.lower())}\s+text\s*(?:,|\))",
            normalized,
        )
    )


def _metadata_filters_ready(sql: str, table_name: str) -> bool:
    return bool(
        sql
        and _has_metadata_filter(sql, "project_id")
        and (table_name != "vec_artifacts" or _has_metadata_filter(sql, "entity_type"))
    )


def _create_vec_sql(table_name: str, dim: int) -> str:
    columns = ["id TEXT PRIMARY KEY", "project_id TEXT"]
    if table_name == "vec_artifacts":
        columns.append("entity_type TEXT")
    columns.append(f"embedding float[{dim}]")
    return f"CREATE VIRTUAL TABLE {table_name} USING vec0({', '.join(columns)})"


async def ensure_vec_table_partitions(db: Any) -> dict[str, bool]:
    """Upgrade legacy vec tables to project-filtered schemas in place.

    The public name is retained for compatibility with the E1.2 implementation
    that first introduced this runtime upgrade.

    Existing vector BLOBs are staged in an ordinary temporary table, enriched
    from their source entity, and copied back inside one managed transaction.
    ``project_id`` and the shared artifact/figure ``entity_type`` are ordinary
    filterable vec0 metadata columns. They constrain KNN results before ``k``
    without the severe sparse-project chunk amplification caused by sqlite-vec
    partition keys. Orphan vectors are retained under explicit sentinel values
    so this structural migration never silently discards research data. The
    function is idempotent and does not re-embed content.

    Cross-process startup callers must invoke this through
    ``Database.initialize_phase2_schema()``. Its sidecar lock is acquired
    before sqlite-vec loads; the SQLite transaction below provides atomic
    rollback but cannot by itself protect an already-loaded peer connection
    from virtual-table schema invalidation.
    """
    results = {table_name: False for table_name in _VEC_TABLE_NAMES}
    if not getattr(db, "vec_available", False):
        return results

    marker_table = await db.fetchone(
        "SELECT 1 AS present FROM sqlite_master "
        "WHERE type = 'table' AND name = 'runtime_schema_upgrades'"
    )
    marker = None
    if marker_table:
        marker = await db.fetchone(
            "SELECT 1 AS present FROM runtime_schema_upgrades WHERE name = ?",
            [_PROJECT_FILTER_UPGRADE_NAME],
        )
    if marker:
        return results

    # sqlite-vec virtual-table DDL from two startup processes must not
    # interleave across tables. Hold one cross-process writer lock for the
    # complete six-table upgrade and completion marker. A per-table lock lets
    # the processes alternate DROP/CREATE operations and can corrupt SQLite's
    # virtual-table shadow schema. Do not even inspect a vec table before this
    # lock: a waiting sqlite-vec connection can retain the old virtual-table
    # schema while the lock owner rebuilds it. The durable completion marker is
    # therefore the only unlocked fast path.
    async with db.transaction(migration_lock=True):
        # Another startup process may have completed the full upgrade while
        # this connection waited. Re-read the durable marker under the lock
        # before touching any sqlite-vec schema.
        locked_marker_table = await db.fetchone(
            "SELECT 1 AS present FROM sqlite_master "
            "WHERE type = 'table' AND name = 'runtime_schema_upgrades'"
        )
        if locked_marker_table:
            locked_marker = await db.fetchone(
                "SELECT 1 AS present FROM runtime_schema_upgrades WHERE name = ?",
                [_PROJECT_FILTER_UPGRADE_NAME],
            )
            if locked_marker:
                return results

        for table_name in _VEC_TABLE_NAMES:
            sql = await _vec_table_sql(db, table_name)
            dim = await current_vec_table_dim(db, table_name)
            if not sql or dim is None or _metadata_filters_ready(sql, table_name):
                continue

            stage = f"_stage_{table_name}_partition_upgrade"
            has_project_column = _has_text_column(sql, "project_id")
            has_entity_type_column = _has_text_column(sql, "entity_type")
            await db.execute(f"DROP TABLE IF EXISTS temp.{stage}")
            if table_name == "vec_artifacts":
                await db.execute(
                    f"CREATE TEMP TABLE {stage}("
                    "id TEXT PRIMARY KEY, project_id TEXT NOT NULL, "
                    "entity_type TEXT NOT NULL, embedding BLOB NOT NULL)"
                )
                existing_project = ", v.project_id" if has_project_column else ""
                existing_type = ", v.entity_type" if has_entity_type_column else ""
                await db.execute(
                    f"""INSERT INTO {stage}
                        (id, project_id, entity_type, embedding)
                        SELECT v.id,
                               COALESCE(a.project_id, f.project_id
                                        {existing_project}, ?),
                               COALESCE(CASE WHEN a.id IS NOT NULL THEN 'artifact'
                                             WHEN f.id IS NOT NULL THEN 'figure'
                                        END{existing_type}, ?),
                               v.embedding
                        FROM {table_name} v
                        LEFT JOIN artifacts a ON a.id = v.id
                        LEFT JOIN figures f ON f.id = v.id""",
                    [_ORPHAN_PROJECT_ID, _ORPHAN_ENTITY_TYPE],
                )
            else:
                _entity_type, source_table = _TABLE_TO_ENTITIES[table_name][0]
                await db.execute(
                    f"CREATE TEMP TABLE {stage}("
                    "id TEXT PRIMARY KEY, project_id TEXT NOT NULL, "
                    "embedding BLOB NOT NULL)"
                )
                existing_project = ", v.project_id" if has_project_column else ""
                await db.execute(
                    f"""INSERT INTO {stage} (id, project_id, embedding)
                        SELECT v.id,
                               COALESCE(s.project_id{existing_project}, ?),
                               v.embedding
                        FROM {table_name} v
                        LEFT JOIN {source_table} s ON s.id = v.id""",
                    [_ORPHAN_PROJECT_ID],
                )

            await db.execute(f"DROP TABLE {table_name}")
            await db.execute(_create_vec_sql(table_name, dim))
            if table_name == "vec_artifacts":
                await db.execute(
                    f"""INSERT INTO {table_name}
                        (id, project_id, entity_type, embedding)
                        SELECT id, project_id, entity_type, embedding FROM {stage}"""
                )
            else:
                await db.execute(
                    f"""INSERT INTO {table_name} (id, project_id, embedding)
                        SELECT id, project_id, embedding FROM {stage}"""
                )
            await db.execute(f"DROP TABLE {stage}")
            results[table_name] = True

        locked_schemas = {
            table_name: await _vec_table_sql(db, table_name) for table_name in _VEC_TABLE_NAMES
        }
        locked_filters_ready = all(
            _metadata_filters_ready(sql, table_name) for table_name, sql in locked_schemas.items()
        )
        locked_marker_table = await db.fetchone(
            "SELECT 1 AS present FROM sqlite_master "
            "WHERE type = 'table' AND name = 'runtime_schema_upgrades'"
        )
        if locked_marker_table and locked_filters_ready:
            await db.execute(
                """INSERT OR IGNORE INTO runtime_schema_upgrades
                   (name, details) VALUES (?, ?)""",
                [
                    _PROJECT_FILTER_UPGRADE_NAME,
                    (
                        "project_id KNN metadata filters on all vec tables; "
                        "entity_type filter on vec_artifacts"
                    ),
                ],
            )

    for table_name, upgraded in results.items():
        if upgraded:
            logger.info("upgraded %s to project-filtered vector schema", table_name)

    return results


# ---------------------------------------------------------------------------
# Reshape (generic)
# ---------------------------------------------------------------------------


async def embedding_space_mismatch(
    db: Any,
    *,
    model_name: str,
    dim: int,
) -> bool:
    """Return whether stored metadata belongs to a different vector space.

    This is the restart-safe half of config migration. A process can stop after
    the new config is atomically saved but before PUT rebuilds the tables. On
    the next boot, dimensions alone are insufficient because two models can
    share a dimension. Any old metadata therefore forces one clean rebuild.
    """
    if not getattr(db, "vec_available", False):
        return False
    row = await db.fetchone(
        """SELECT 1 AS mismatch
           FROM embedding_metadata
           WHERE model_name <> ? OR dimensions <> ?
           LIMIT 1""",
        [model_name, dim],
    )
    return row is not None


async def reshape_vec_table(
    db: Any,
    table_name: str,
    *,
    dim: int,
    force: bool = False,
) -> int:
    """Drop + recreate `table_name` at `dim`; mark its entities pending.

    Returns the count of entities in the corresponding entity table
    (claims for vec_claims, journal for vec_journal, etc.) — the same
    number that `needs_reembed` will report True for until backfill
    repopulates them. Safe to call when the table is already at `dim`
    (idempotent fast-path: skip drop, return current pending count), unless
    `force=True`. A forced rebuild is used when model/input-space identity
    changes without a dimension change, preventing mixed-space vectors.

    Pending-signal logic per entity type:
      - `vec_claims`: `UPDATE claims SET embedding_pending = 1`
      - all others: `DELETE FROM embedding_metadata WHERE entity_type = ?`
        — the v2.5.5 3-tuple `needs_reembed` returns True for any entity
        without a current-config-matching metadata row.

    Raises:
      ValueError for non-positive `dim` or unknown `table_name`.
    """
    if dim <= 0:
        raise ValueError(f"reshape_vec_table: dim must be positive (got {dim})")
    if table_name not in _TABLE_TO_ENTITIES:
        raise ValueError(
            f"reshape_vec_table: unknown table {table_name!r}; expected one of {_VEC_TABLE_NAMES}"
        )
    entities = _TABLE_TO_ENTITIES[table_name]

    if not getattr(db, "vec_available", False):
        # No sqlite-vec → no vec_* table to reshape. Still flag pending
        # so the moment vec loads (e.g. via a config update or extension
        # install), backfill picks the work up.
        await _mark_pending(db, table_name, entities)
        await db.commit()
        return await _count_entity_rows(db, entities)

    existing_dim = await current_vec_table_dim(db, table_name)
    if existing_dim == dim and not force:
        logger.info("reshape_vec_table: %s already at dim=%d; no-op", table_name, dim)
        return await _count_pending(db, table_name, entities)

    if existing_dim == dim and force:
        # A document-space change at the same dimension only needs an index
        # reset.  Preserve the vec0 schema so already-running API/worker
        # connections never observe a DROP/CREATE invalidation.
        logger.info(
            "reshape_vec_table: clearing %s at unchanged dim=%d",
            table_name,
            dim,
        )
        async with db.transaction():
            await db.execute(f"DELETE FROM {table_name}")
            await _mark_pending(db, table_name, entities)
        return await _count_entity_rows(db, entities)

    logger.info(
        "reshape_vec_table: dropping %s (was dim=%s) and recreating at dim=%d",
        table_name,
        existing_dim,
        dim,
    )
    # v2.7.0.7 — crash-safety. With sqlite3's default isolation_level='',
    # a bare DROP TABLE runs in autocommit mode, so a crash between the DROP
    # and the CREATE left the vec table permanently GONE (no backup, every
    # entity stranded out of vector search). Wrap DROP+CREATE+mark-pending in
    # one explicit transaction: SQLite DDL is transactional, so a crash before
    # COMMIT rolls the DROP back and the old table survives intact.
    async with db.transaction():
        await db.execute(f"DROP TABLE IF EXISTS {table_name}")
        await db.execute(_create_vec_sql(table_name, dim))
        await _mark_pending(db, table_name, entities)
    return await _count_entity_rows(db, entities)


async def reshape_all_vec_tables_if_needed(
    db: Any,
    *,
    dim: int,
    force: bool = False,
) -> dict[str, tuple[bool, int]]:
    """Iterate every known vec_* table; reshape-if-needed; return per-table outcome.

    Output shape: `{ table_name: (did_reshape, pending_count) }`.
    `did_reshape` is True iff the table was actually dropped and rebuilt
    at a new dim; `pending_count` is the post-operation pending count.
    """
    out: dict[str, tuple[bool, int]] = {}
    for tbl in _VEC_TABLE_NAMES:
        entities = _TABLE_TO_ENTITIES[tbl]
        existing_dim = await current_vec_table_dim(db, tbl)
        if existing_dim == dim and not force:
            pending = await _count_pending(db, tbl, entities)
            out[tbl] = (False, pending)
        else:
            pending = await reshape_vec_table(db, tbl, dim=dim, force=force)
            out[tbl] = (True, pending)
    return out


# ---------------------------------------------------------------------------
# Backward-compat thin wrappers (v2.4 surface)
# ---------------------------------------------------------------------------


async def reshape_vec_claims(db: Any, *, dim: int) -> int:
    """v2.4-compat: reshape vec_claims and mark its claims pending."""
    return await reshape_vec_table(db, "vec_claims", dim=dim)


async def reshape_vec_claims_if_needed(db: Any, *, dim: int) -> tuple[bool, int]:
    """v2.4-compat startup-hook wrapper for vec_claims only.

    Returns `(did_reshape, claims_pending)`. New code should prefer
    `reshape_all_vec_tables_if_needed` which covers every entity type.
    """
    existing_dim = await current_vec_table_dim(db, "vec_claims")
    if existing_dim == dim:
        return (False, await _count_pending(db, "vec_claims", _TABLE_TO_ENTITIES["vec_claims"]))
    pending = await reshape_vec_table(db, "vec_claims", dim=dim)
    return (True, pending)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _mark_pending(
    db: Any,
    table_name: str,
    entities: tuple[tuple[str, str], ...],
) -> None:
    """Flip the pending signal for every entity of this type.

    `vec_claims` keeps the legacy `embedding_pending` flag for readers that
    still inspect it. Every entity type, including claims, also deletes
    embedding metadata because metadata absence is the authoritative pending
    signal used by the current backfill cursor.
    """
    if table_name == "vec_claims":
        entity_type, entity_table = entities[0]
        await db.execute(f"UPDATE {entity_table} SET embedding_pending = 1")
        await db.execute(
            "DELETE FROM embedding_metadata WHERE entity_type = ?",
            [entity_type],
        )
    else:
        for entity_type, _entity_table in entities:
            await db.execute(
                "DELETE FROM embedding_metadata WHERE entity_type = ?",
                [entity_type],
            )


async def _count_entity_rows(db: Any, entities: tuple[tuple[str, str], ...]) -> int:
    total = 0
    for _entity_type, entity_table in entities:
        row = await db.fetchone(f"SELECT COUNT(*) AS n FROM {entity_table}")
        total += int((row or {}).get("n") or 0)
    return total


async def _count_pending(
    db: Any,
    table_name: str,
    entities: tuple[tuple[str, str], ...],
) -> int:
    """Post-op pending count, using the appropriate signal per table."""
    if table_name == "vec_claims":
        _entity_type, entity_table = entities[0]
        row = await db.fetchone(
            f"SELECT COUNT(*) AS n FROM {entity_table} WHERE embedding_pending = 1"
        )
        return int((row or {}).get("n") or 0)

    total = 0
    for entity_type, entity_table in entities:
        row = await db.fetchone(
            f"""
            SELECT COUNT(*) AS n FROM {entity_table} e
            WHERE NOT EXISTS (
                SELECT 1 FROM embedding_metadata m
                WHERE m.entity_type = ? AND m.entity_id = e.id
                  AND m.project_id = e.project_id
            )
            """,
            [entity_type],
        )
        total += int((row or {}).get("n") or 0)
    return total


async def _count_claims(db: Any) -> int:
    """Backward-compat: kept because external code may import it."""
    return await _count_entity_rows(db, _TABLE_TO_ENTITIES["vec_claims"])


async def _count_claims_pending(db: Any) -> int:
    """Backward-compat: kept because external code may import it."""
    return await _count_pending(db, "vec_claims", _TABLE_TO_ENTITIES["vec_claims"])
