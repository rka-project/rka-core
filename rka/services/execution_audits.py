"""Append-only audit records for executed work (maker-checker, issue #220).

An audit states that someone checked a mission, an experiment run or an
observation, and what they concluded. It never changes the thing it refers to,
and a later audit never changes an earlier one. Reads report the latest verdict,
or ``unverified`` when nobody has checked.
"""

from __future__ import annotations

import json
import re

from rka.infra.ids import generate_id
from rka.models.execution_audit import AuditSummary, ExecutionAudit, ExecutionAuditCreate
from rka.services.base import BaseService


class AuditTargetNotFoundError(ValueError):
    """The audited record, or a cited evidence locator, is not in the project."""


def _tool_key(name: object) -> str:
    """A free-text tool name reduced to its letters and digits, lower-cased."""
    return re.sub(r"[^a-z0-9]", "", str(name or "").lower())


_TARGET_TABLES = {
    "mission": "missions",
    "experiment_run": "experiment_runs",
    "experiment_observation": "experiment_observations",
}


class ExecutionAuditService(BaseService):
    async def record(self, data: ExecutionAuditCreate) -> ExecutionAudit:
        self._validate_actor(data.auditor_actor)
        audit_id = generate_id("execution_audit")
        async with self.db.transaction():
            await self._require(_TARGET_TABLES[data.target_type], data.target_id, "target_id")
            locators = self._canonical_link_ids(data.evidence_locators)
            for locator_id in locators:
                await self._require("evidence_locators", locator_id, "evidence_locators")
            await self.db.execute(
                """INSERT INTO execution_audits
                   (id, project_id, target_type, target_id, auditor_actor, auditor_tool,
                    verdict, checks, evidence_locators, summary)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    audit_id,
                    self.project_id,
                    data.target_type,
                    data.target_id,
                    data.auditor_actor,
                    data.auditor_tool,
                    data.verdict,
                    json.dumps([check.model_dump() for check in data.checks]),
                    json.dumps(locators),
                    data.summary,
                ],
            )
            await self.audit(
                "create",
                "execution_audit",
                audit_id,
                data.auditor_actor,
                {
                    "target_type": data.target_type,
                    "target_id": data.target_id,
                    "verdict": data.verdict,
                },
            )
        created = await self.get(audit_id)
        assert created is not None
        return created

    async def get(self, audit_id: str) -> ExecutionAudit | None:
        row = await self.db.fetchone(
            "SELECT * FROM execution_audits WHERE id = ? AND project_id = ?",
            [audit_id, self.project_id],
        )
        return (await self._from_rows([row]))[0] if row else None

    async def list(
        self,
        *,
        target_type: str | None = None,
        target_id: str | None = None,
        verdict: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[ExecutionAudit]:
        clauses, params = ["project_id = ?"], [self.project_id]
        for column, value in (
            ("target_type", target_type),
            ("target_id", target_id),
            ("verdict", verdict),
        ):
            if value is not None:
                clauses.append(f"{column} = ?")
                params.append(value)
        rows = await self.db.fetchall(
            f"""SELECT * FROM execution_audits WHERE {" AND ".join(clauses)}
                ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?""",
            [*params, limit, offset],
        )
        return await self._from_rows(rows)

    async def summaries(self, target_type: str, target_ids: list[str]) -> dict[str, AuditSummary]:
        """Latest audit state per target; a target with no audit is ``unverified``."""
        result = {target_id: AuditSummary() for target_id in target_ids}
        if not target_ids:
            return result
        marks = ",".join("?" for _ in target_ids)
        rows = await self.db.fetchall(
            f"""SELECT id, target_id, verdict, auditor_tool, created_at,
                       COUNT(*) OVER (PARTITION BY target_id) AS audit_count,
                       ROW_NUMBER() OVER (
                           PARTITION BY target_id ORDER BY created_at DESC, id DESC
                       ) AS position
                FROM execution_audits
                WHERE project_id = ? AND target_type = ? AND target_id IN ({marks})""",
            [self.project_id, target_type, *target_ids],
        )
        for row in rows:
            if row["position"] == 1:
                result[row["target_id"]] = AuditSummary(
                    status=row["verdict"],
                    audit_id=row["id"],
                    independent=await self._independent(
                        target_type, row["target_id"], row["auditor_tool"]
                    ),
                    audited_at=row["created_at"],
                    audit_count=row["audit_count"],
                )
        return result

    async def _require(self, table: str, record_id: str, field: str) -> None:
        row = await self.db.fetchone(
            f"SELECT id FROM {table} WHERE id = ? AND project_id = ?",
            [record_id, self.project_id],
        )
        if row is None:
            raise AuditTargetNotFoundError(
                f"{field} {record_id!r} not found in project {self.project_id}"
            )

    async def _independent(
        self, target_type: str, target_id: str, auditor_tool: str | None
    ) -> bool | None:
        """Whether the auditor differs from whoever is recorded as the executor.

        Derived on every read from the provenance recorded now, not stored with
        the audit: a report submitted after an audit can name the executor, and
        a stored answer would then be wrong for good.

        ``None`` when either side is not recorded. Tool names are free text, so
        they are compared without case, spacing or punctuation, and one name
        containing the other counts as the same tool ("codex" and "Codex CLI").
        A doubtful case therefore reads as not independent.
        """
        auditor = _tool_key(auditor_tool)
        if not auditor:
            return None
        executors = await self._recorded_executors(target_type, target_id)
        if not executors:
            return None
        return not any(auditor in executor or executor in auditor for executor in executors)

    async def _recorded_executors(self, target_type: str, target_id: str) -> set[str]:
        if target_type == "mission":
            mission_ids = [target_id]
        else:
            ids = [target_id]
            if target_type == "experiment_observation":
                row = await self.db.fetchone(
                    "SELECT run_id FROM experiment_observations WHERE id = ? AND project_id = ?",
                    [target_id, self.project_id],
                )
                if row:
                    ids.append(row["run_id"])
            marks = ",".join("?" for _ in ids)
            rows = await self.db.fetchall(
                f"""SELECT DISTINCT source_id FROM entity_links
                    WHERE project_id = ? AND source_type = 'mission'
                      AND link_type = 'produced'
                      AND target_type IN ('experiment_run', 'experiment_observation')
                      AND target_id IN ({marks})""",
                [self.project_id, *ids],
            )
            mission_ids = [row["source_id"] for row in rows]
        executors: set[str] = set()
        for mission_id in mission_ids:
            row = await self.db.fetchone(
                "SELECT executor_target, report FROM missions WHERE id = ? AND project_id = ?",
                [mission_id, self.project_id],
            )
            if not row:
                continue
            executors.add(_tool_key(row["executor_target"]))
            report = self._json_loads(row["report"], None)
            tool = (
                ((report or {}).get("executor_meta") or {}).get("tool")
                if isinstance(report, dict)
                else None
            )
            executors.add(_tool_key(tool))
        executors.discard("")
        return executors

    async def _from_rows(self, rows: list[dict]) -> list[ExecutionAudit]:
        audits = []
        for row in rows:
            data = dict(row)
            data["checks"] = self._json_loads(data.get("checks"), [])
            data["evidence_locators"] = self._json_loads(data.get("evidence_locators"), [])
            data["independent"] = await self._independent(
                data["target_type"], data["target_id"], data.get("auditor_tool")
            )
            audits.append(ExecutionAudit(**data))
        return audits
