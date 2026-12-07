-- Execution provenance for missions: who ran the work, from which commit, in
-- which workspace, and which experiment it carries out. Recorded metadata
-- only; Core does not dispatch or resume executors.
--
-- linked_experiment_id is validated in the service against the project's
-- experiments. It carries no foreign key so that a knowledge pack can import
-- missions before experiments, as it does today.
ALTER TABLE missions ADD COLUMN executor_target TEXT;
ALTER TABLE missions ADD COLUMN executor_model TEXT;
ALTER TABLE missions ADD COLUMN workspace_ref TEXT;
ALTER TABLE missions ADD COLUMN base_commit_sha TEXT;
ALTER TABLE missions ADD COLUMN session_ref TEXT;            -- JSON: {tool, session_id}
ALTER TABLE missions ADD COLUMN linked_experiment_id TEXT;
CREATE INDEX idx_missions_linked_experiment
    ON missions(project_id, linked_experiment_id)
    WHERE linked_experiment_id IS NOT NULL;
