-- Migration 064: one literature record per DOI, whatever its spelling (#269).
--
-- DOIs are case-insensitive and arrive bare, as resolver URLs or labelled
-- "doi:". literature.doi keeps the spelling it was given (display, BibTeX);
-- literature.doi_normalized holds rka_normalize_doi(doi) — the Python
-- normaliser in rka/infra/doi.py, registered on every connection — and a
-- per-project unique index on doi_normalized joins the exact one on doi.
--
-- Records that already collide after normalisation are kept intact: no row
-- is merged, deleted or rewritten. The oldest record of each collision group
-- receives the normalised value; the others keep a NULL doi_normalized,
-- which lets the unique index be created. "Oldest" orders created_at as
-- stored text, then id: rows written with and without fractional seconds in
-- the same second sort by text, not by instant. The others are reported by
-- pending maintenance as literature_doi_collisions (GET /api/maintenance,
-- rka_query operation pending_maintenance).

ALTER TABLE literature ADD COLUMN doi_normalized TEXT;

-- Backfilling a derived column changes no research content. Suspend the
-- semantic change-ledger trigger so the upgrade does not report every
-- literature record with a DOI as changed; it is recreated unchanged below.
DROP TRIGGER IF EXISTS trg_change_literature_update;

UPDATE literature
SET doi_normalized = rka_normalize_doi(doi)
WHERE id IN (
    SELECT id FROM (
        SELECT id,
               ROW_NUMBER() OVER (
                   PARTITION BY project_id, rka_normalize_doi(doi)
                   ORDER BY created_at, id
               ) AS position
        FROM literature
        WHERE rka_normalize_doi(doi) IS NOT NULL
    )
    WHERE position = 1
);

CREATE TRIGGER IF NOT EXISTS trg_change_literature_update
AFTER UPDATE ON literature
BEGIN
    INSERT INTO change_events (
        project_id, source_table, operation, entity_type, entity_id
    ) VALUES (
        COALESCE(NEW.project_id, OLD.project_id, 'proj_default'),
        'literature', 'update', 'literature', NEW.id
    );
END;

-- idx_literature_project_doi (migration 006, exact spelling) stays: existing
-- data satisfies it, and it still refuses an exact duplicate from a writer
-- that bypasses the services (the sqlite3 shell, an older runtime) and so
-- does not fill doi_normalized.
CREATE UNIQUE INDEX IF NOT EXISTS idx_literature_project_doi_normalized
    ON literature(project_id, doi_normalized)
    WHERE doi_normalized IS NOT NULL;

-- The records kept without a normalised DOI, which the services check by
-- reading before a write and pending maintenance lists.
CREATE INDEX IF NOT EXISTS idx_literature_unassigned_doi
    ON literature(project_id, doi)
    WHERE doi_normalized IS NULL AND doi IS NOT NULL;
