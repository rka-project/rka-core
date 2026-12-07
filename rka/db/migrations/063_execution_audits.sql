-- Independent checks of executed work (maker-checker). One row per audit,
-- append-only: an audit never rewrites the report, run or observation it
-- refers to, and a later audit never rewrites an earlier one.
CREATE TABLE execution_audits (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE RESTRICT,
    target_type TEXT NOT NULL
        CHECK (target_type IN ('mission', 'experiment_run', 'experiment_observation')),
    target_id TEXT NOT NULL CHECK (length(trim(target_id)) > 0),
    auditor_actor TEXT NOT NULL
        CHECK (auditor_actor IN ('brain', 'executor', 'pi', 'llm', 'web_ui', 'system')),
    auditor_tool TEXT,
    verdict TEXT NOT NULL
        CHECK (verdict IN ('verified', 'verified_with_caveats', 'disputed', 'failed')),
    checks TEXT NOT NULL DEFAULT '[]',              -- JSON: [{dimension, status, note}]
    evidence_locators TEXT NOT NULL DEFAULT '[]',   -- JSON: [elc_...]
    summary TEXT NOT NULL CHECK (length(trim(summary)) > 0),
    -- 1: auditor differs from the recorded executor; 0: same; NULL: not known.
    independent INTEGER CHECK (independent IN (0, 1)),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX idx_execution_audits_target
    ON execution_audits(project_id, target_type, target_id, created_at);

CREATE TRIGGER trg_execution_audits_no_update
BEFORE UPDATE ON execution_audits
BEGIN
    SELECT RAISE(ABORT, 'execution audits are append-only');
END;

CREATE TRIGGER trg_execution_audits_no_delete
BEFORE DELETE ON execution_audits
WHEN NOT EXISTS (
    SELECT 1 FROM project_deletion_authorizations AS authorization
    WHERE authorization.project_id = OLD.project_id
)
BEGIN
    SELECT RAISE(ABORT, 'execution audits are append-only');
END;
