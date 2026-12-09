"""Claim verification pack: everything needed to check a statement, in one read.

Read-only. It assembles records that already exist (claims, their scope
contracts, reviewed evidence relations, observations, evidence locators,
contradiction edges, review flags and execution audits) and adds warnings. It
never writes, never synthesises prose and never decides whether a claim is
true; authoring belongs to the caller.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from rka.models.execution_audit import AuditSummary
from rka.services.base import BaseService
from rka.services.claims import ClaimService
from rka.services.currentness import currentness
from rka.services.execution_audits import ExecutionAuditService

if TYPE_CHECKING:
    from rka.services.search import SearchService

#: Audit states that count as a passing check of executed work.
PASSING_AUDIT_STATES = frozenset({"verified", "verified_with_caveats"})

MAX_CLAIMS = 100
#: SQLite's default bound-parameter limit is 999 on older builds.
_CHUNK = 400

_OBSERVATION_FIELDS = (
    "id",
    "run_id",
    "name",
    "kind",
    "direction",
    "summary",
    "value_real",
    "value_text",
    "unit",
    "sample_size",
    "uncertainty_note",
    "observed_at",
)
_LOCATOR_FIELDS = (
    "id",
    "source_kind",
    "artifact_id",
    "repository_url",
    "commit_sha",
    "relative_path",
    "locator_kind",
    "locator_start",
    "locator_end",
    "locator_value",
    "content_hash",
    "label",
)
_RUN_FIELDS = (
    "id",
    "experiment_id",
    "plan_version",
    "label",
    "status",
    "repository_url",
    "commit_sha",
    "working_tree_state",
    "completed_at",
)
_SCOPE_FIELDS = (
    "revision",
    "conditions",
    "uncertainty",
    "uncertainty_note",
    "extension_policy",
    "allowed_extensions",
    "prohibited_extensions",
    "falsifier_status",
    "falsifier",
    "falsifier_rationale",
    "disconfirming_claim_ids",
    "review_status",
)


def _unique(values: list[str] | None) -> list[str]:
    seen: dict[str, None] = {}
    for value in values or []:
        value = (value or "").strip()
        if value:
            seen.setdefault(value)
    return list(seen)


def _warning(code: str, message: str, **refs: Any) -> dict:
    return {"code": code, "message": message, **refs}


class ClaimVerificationPackService(BaseService):
    async def build(
        self,
        *,
        claim_ids: list[str] | None = None,
        cluster_ids: list[str] | None = None,
        research_question_ids: list[str] | None = None,
        angle_queries: list[str] | None = None,
        limit: int = 25,
        seed_limit: int = 8,
        search_service: "SearchService | None" = None,
    ) -> dict:
        claim_ids = _unique(claim_ids)
        cluster_ids = _unique(cluster_ids)
        research_question_ids = _unique(research_question_ids)
        angle_queries = _unique(angle_queries)
        if not (claim_ids or cluster_ids or research_question_ids or angle_queries):
            raise ValueError(
                "give at least one of claim_ids, cluster_ids, "
                "research_question_ids or angle_queries"
            )
        if angle_queries and search_service is None:
            raise ValueError("angle_queries requires a search_service")
        limit = max(1, min(int(limit), MAX_CLAIMS))

        # ── Selection: every claim records why it was included. ──
        selected: dict[str, dict] = {}
        not_found: dict[str, list[str]] = {}

        def include(claim_id: str, via: dict) -> None:
            selected.setdefault(claim_id, via)

        known = await self._existing("claims", claim_ids)
        for claim_id in claim_ids:
            if claim_id in known:
                include(claim_id, {"via": "claim_id"})
        self._note_missing(not_found, "claim_ids", claim_ids, known)

        rq_clusters: list[tuple[str, str]] = []
        if research_question_ids:
            known_rq = await self._existing(
                "decisions", research_question_ids, extra="AND kind = 'research_question'"
            )
            self._note_missing(not_found, "research_question_ids", research_question_ids, known_rq)
            rows = await self._in(
                """SELECT id, research_question_id FROM evidence_clusters
                   WHERE project_id = ? AND research_question_id IN ({marks})
                   ORDER BY created_at, id""",
                [r for r in research_question_ids if r in known_rq],
            )
            rq_clusters = [(row["id"], row["research_question_id"]) for row in rows]

        known_clusters = await self._existing("evidence_clusters", cluster_ids)
        self._note_missing(not_found, "cluster_ids", cluster_ids, known_clusters)
        cluster_via: dict[str, dict] = {}
        search_cluster_via: dict[str, dict] = {}
        for cluster_id in cluster_ids:
            if cluster_id in known_clusters:
                cluster_via.setdefault(cluster_id, {"via": "cluster", "cluster_id": cluster_id})
        for cluster_id, rq_id in rq_clusters:
            cluster_via.setdefault(
                cluster_id,
                {
                    "via": "research_question",
                    "research_question_id": rq_id,
                    "cluster_id": cluster_id,
                },
            )

        search_claims: list[tuple[str, dict]] = []
        if angle_queries:
            scoped = search_service.with_project(self.project_id)
            for query in angle_queries:
                hits = await scoped.search(
                    query, entity_types=["claim", "cluster"], limit=max(1, min(seed_limit, 50))
                )
                for rank, hit in enumerate(hits):
                    via = {"via": "search", "query": query, "rank": rank}
                    if hit.entity_type == "claim":
                        search_claims.append((hit.entity_id, via))
                    elif hit.entity_type == "cluster":
                        search_cluster_via.setdefault(
                            hit.entity_id, {**via, "cluster_id": hit.entity_id}
                        )

        # Order: named claims, members of named clusters and research
        # questions, direct search hits, then members of clusters found by
        # search. Under ``limit`` the caller's explicit choices win.
        all_clusters = {**search_cluster_via, **cluster_via}
        by_cluster: dict[str, list[str]] = {}
        if all_clusters:
            members = await self._in(
                """SELECT e.cluster_id, e.source_claim_id
                   FROM claim_edges AS e
                   JOIN claims AS c
                     ON c.id = e.source_claim_id AND c.project_id = e.project_id
                   WHERE e.project_id = ? AND e.relation = 'member_of'
                     AND e.cluster_id IN ({marks})
                   ORDER BY c.created_at, c.id""",
                list(all_clusters),
            )
            for row in members:
                by_cluster.setdefault(row["cluster_id"], []).append(row["source_claim_id"])
        for cluster_id, via in cluster_via.items():
            for claim_id in by_cluster.get(cluster_id, []):
                include(claim_id, via)
        for claim_id, via in search_claims:
            include(claim_id, via)
        for cluster_id, via in search_cluster_via.items():
            if cluster_id not in cluster_via:
                for claim_id in by_cluster.get(cluster_id, []):
                    include(claim_id, via)

        # A search index can name a claim that no longer exists.
        present = await self._existing("claims", list(selected))
        matched_ids = [claim_id for claim_id in selected if claim_id in present]
        matched = len(matched_ids)
        chosen = matched_ids[:limit]
        claims = await self._claims(chosen)

        # ── Evidence, contradictions, flags and audits, batched. ──
        relations = await self._in(
            """SELECT * FROM claim_evidence_relations
               WHERE project_id = ? AND status = 'active' AND claim_id IN ({marks})
               ORDER BY created_at, id""",
            chosen,
        )
        observation_ids = _unique([row["observation_id"] for row in relations])
        observations = {
            row["id"]: row
            for row in await self._in(
                "SELECT * FROM experiment_observations WHERE project_id = ? AND id IN ({marks})",
                observation_ids,
            )
        }
        locators: dict[str, list[dict]] = {}
        for row in await self._in(
            """SELECT * FROM evidence_locators
               WHERE project_id = ? AND observation_id IN ({marks})
               ORDER BY created_at, id""",
            observation_ids,
        ):
            locators.setdefault(row["observation_id"], []).append(
                {field: row[field] for field in _LOCATOR_FIELDS}
            )
        run_ids = _unique([row["run_id"] for row in observations.values()])
        runs = {
            row["id"]: row
            for row in await self._in(
                "SELECT * FROM experiment_runs WHERE project_id = ? AND id IN ({marks})",
                run_ids,
            )
        }

        audits = ExecutionAuditService(self.db, project_id=self.project_id)
        observation_audits = await audits.summaries("experiment_observation", observation_ids)
        run_audits = await audits.summaries("experiment_run", run_ids)
        missions = await self._missions(run_ids, observation_ids)
        mission_audits = await audits.summaries(
            "mission", _unique([m["id"] for items in missions.values() for m in items])
        )

        edges = await self._contradictions(chosen)
        memberships = await self._memberships(chosen)
        flags = await self._review_flags(chosen, memberships)

        packs = []
        warning_counts: dict[str, int] = {}
        for claim_id in chosen:
            claim = claims[claim_id]
            warnings: list[dict] = []
            evidence = []
            roles: dict[str, int] = {}
            directions: dict[str, int] = {}
            for relation in relations:
                if relation["claim_id"] != claim_id:
                    continue
                observation = observations.get(relation["observation_id"])
                if observation is None:
                    continue
                roles[relation["role"]] = roles.get(relation["role"], 0) + 1
                directions[observation["direction"]] = (
                    directions.get(observation["direction"], 0) + 1
                )
                run = runs.get(observation["run_id"])
                obs_audit = observation_audits[observation["id"]]
                run_audit = run_audits.get(observation["run_id"], AuditSummary())
                linked = [
                    {**mission, "audit": mission_audits[mission["id"]].model_dump()}
                    for mission in (
                        missions.get(observation["id"], [])
                        + missions.get(observation["run_id"], [])
                    )
                ]
                linked = list({m["id"]: m for m in linked}.values())
                evidence.append(
                    {
                        "relation_id": relation["id"],
                        "role": relation["role"],
                        "reviewed_by": relation["reviewed_by"],
                        "review_reason": relation["review_reason"],
                        "candidate_id": relation["candidate_id"],
                        "observation": {
                            **{field: observation[field] for field in _OBSERVATION_FIELDS},
                            "audit": obs_audit.model_dump(),
                        },
                        "locators": locators.get(observation["id"], []),
                        "run": (
                            {
                                **{field: run[field] for field in _RUN_FIELDS},
                                "audit": run_audit.model_dump(),
                            }
                            if run is not None
                            else None
                        ),
                        "missions": linked,
                    }
                )
                if not locators.get(observation["id"]):
                    warnings.append(
                        _warning(
                            "observation_without_locator",
                            "Observation has no evidence locator; its value cannot be "
                            "traced to exact bytes.",
                            observation_id=observation["id"],
                        )
                    )
                if run is not None and run["status"] != "succeeded":
                    warnings.append(
                        _warning(
                            "run_not_succeeded",
                            f"Run status is {run['status']}.",
                            run_id=run["id"],
                        )
                    )
                # Each target is audited on its own. A run or mission with no
                # passing audit is always reported. Observations are rarely
                # audited one by one, so only a recorded non-passing audit of
                # an observation is reported, not the absence of one.
                warnings.extend(self._audit_warnings("run", observation["run_id"], run_audit))
                if obs_audit.status != "unverified":
                    warnings.extend(
                        self._audit_warnings("observation", observation["id"], obs_audit)
                    )
                for mission in linked:
                    warnings.extend(
                        self._audit_warnings(
                            "mission", mission["id"], mission_audits[mission["id"]]
                        )
                    )

            scope = claim.scope_contract
            contradictions = edges.get(claim_id, [])
            claim_flags = flags.get(claim_id, [])
            if claim.evidence_status == "unassessed":
                warnings.append(
                    _warning(
                        "claim_not_reviewed",
                        "evidence_status is unassessed: no scientific-support review "
                        "has been recorded for this claim.",
                    )
                )
            elif claim.evidence_status in {"contradicted", "inconclusive"}:
                warnings.append(
                    _warning(
                        f"claim_evidence_{claim.evidence_status}",
                        f"The recorded evidence assessment is {claim.evidence_status}.",
                    )
                )
            # Currency comes from the shared projection: a retracted or
            # superseded claim has staleness green and is still not current.
            currency = claim.currentness or {}
            if currency.get("is_current") is False:
                warnings.append(
                    _warning(
                        "claim_not_current",
                        claim.stale_reason
                        or "The claim is not current: " + ", ".join(currency.get("reasons") or []),
                        reasons=currency.get("reasons") or [],
                    )
                )
            elif currency.get("warnings"):
                warnings.append(
                    _warning(
                        "claim_currency_uncertain",
                        claim.stale_reason
                        or "Currency is in doubt: " + ", ".join(currency["warnings"]),
                        reasons=currency["warnings"],
                    )
                )
            if claim.scope_readiness != "ready":
                warnings.append(
                    _warning(
                        "scope_not_ready",
                        f"Claim scope is {claim.scope_readiness}; the conditions under "
                        "which the claim holds are not fully stated or reviewed.",
                        scope_readiness=claim.scope_readiness,
                    )
                )
            # A resolved contradiction keeps its edge; the rejected side is
            # marked not current. Only a current rival is an open contradiction.
            open_rivals = _unique([item["claim_id"] for item in contradictions if item["current"]])
            if open_rivals:
                warnings.append(
                    _warning(
                        "open_contradiction",
                        f"{len(open_rivals)} current contradicting claim(s) are linked.",
                        claim_ids=open_rivals,
                    )
                )
            if roles.get("counterevidence"):
                warnings.append(
                    _warning(
                        "counterevidence_present",
                        f"{roles['counterevidence']} reviewed observation(s) count "
                        "against this claim.",
                    )
                )
            if not evidence:
                warnings.append(
                    _warning(
                        "no_reviewed_evidence",
                        "No active reviewed evidence relation links an observation to this claim.",
                    )
                )
            # One warning per (code, target): a run shared by several
            # observations is reported once.
            warnings = list({json.dumps(item, sort_keys=True): item for item in warnings}.values())
            for item in warnings:
                warning_counts[item["code"]] = warning_counts.get(item["code"], 0) + 1

            packs.append(
                {
                    "claim": {
                        "id": claim.id,
                        "content": claim.content,
                        "claim_type": claim.claim_type,
                        "confidence": claim.confidence,
                        "verified": claim.verified,
                        "evidence_status": claim.evidence_status,
                        "contradicted": claim.contradicted,
                        "stale": claim.stale,
                        "staleness": claim.staleness,
                        "stale_reason": claim.stale_reason,
                        "staleness_verdict": claim.staleness_verdict,
                        "currentness": claim.currentness,
                        "source_entry_id": claim.source_entry_id,
                        "updated_at": claim.updated_at,
                    },
                    "included_via": selected[claim_id],
                    "scope": {
                        "readiness": claim.scope_readiness,
                        "findings": [item.model_dump() for item in claim.scope_findings],
                        "contract": (
                            {field: getattr(scope, field) for field in _SCOPE_FIELDS}
                            if scope is not None
                            else None
                        ),
                    },
                    "evidence": evidence,
                    "evidence_summary": {"by_role": roles, "by_direction": directions},
                    "contradictions": contradictions,
                    "review_flags": claim_flags,
                    "clusters": memberships.get(claim_id, []),
                    "warnings": warnings,
                }
            )

        return {
            "project_id": self.project_id,
            "claims": packs,
            "claim_count": len(packs),
            "matched_count": matched,
            "truncated": matched > len(packs),
            "not_found": not_found,
            "warning_counts": warning_counts,
        }

    # ── Helpers ──────────────────────────────────────────────

    @staticmethod
    def _audit_warnings(kind: str, target_id: str, audit: AuditSummary) -> list[dict]:
        if audit.status == "unverified":
            return [
                _warning(
                    f"{kind}_not_audited",
                    f"No execution audit has been recorded for this {kind}.",
                    **{f"{kind}_id": target_id},
                )
            ]
        if audit.status not in PASSING_AUDIT_STATES:
            return [
                _warning(
                    f"{kind}_audit_{audit.status}",
                    f"The latest execution audit of this {kind} is {audit.status}.",
                    **{f"{kind}_id": target_id, "audit_id": audit.audit_id},
                )
            ]
        if audit.independent is False:
            return [
                _warning(
                    f"{kind}_audit_not_independent",
                    f"The passing audit of this {kind} was made with the same tool "
                    "that executed the work.",
                    **{f"{kind}_id": target_id, "audit_id": audit.audit_id},
                )
            ]
        return []

    @staticmethod
    def _note_missing(
        target: dict[str, list[str]], key: str, asked: list[str], known: set[str]
    ) -> None:
        missing = [value for value in asked if value not in known]
        if missing:
            target[key] = missing

    async def _in(self, sql: str, ids: list[str]) -> list[dict]:
        """Run a project-scoped ``IN`` query in chunks; ``{marks}`` is the id list."""
        rows: list[dict] = []
        for start in range(0, len(ids), _CHUNK):
            chunk = ids[start : start + _CHUNK]
            marks = ",".join("?" for _ in chunk)
            # Each id list is bound once per ``{marks}`` occurrence.
            params = [self.project_id] + chunk * sql.count("{marks}")
            rows.extend(
                dict(row) for row in await self.db.fetchall(sql.replace("{marks}", marks), params)
            )
        return rows

    async def _existing(self, table: str, ids: list[str], *, extra: str = "") -> set[str]:
        rows = await self._in(
            f"SELECT id FROM {table} WHERE project_id = ? AND id IN ({{marks}}) {extra}", ids
        )
        return {row["id"] for row in rows}

    async def _claims(self, claim_ids: list[str]) -> dict:
        service = ClaimService(self.db, project_id=self.project_id)
        rows = await self._in(
            f"""SELECT c.*, {ClaimService._CONTRADICTED_PROJECTION},
                       {ClaimService._SCOPE_PROJECTION}
                FROM claims AS c
                {ClaimService._SCOPE_JOIN}
                WHERE c.project_id = ? AND c.id IN ({{marks}})""",
            claim_ids,
        )
        return {row["id"]: service._row_to_model(row) for row in rows}

    async def _contradictions(self, claim_ids: list[str]) -> dict[str, list[dict]]:
        rows = await self._in(
            """SELECT e.id, e.source_claim_id, e.target_claim_id, e.confidence,
                      e.created_at
               FROM claim_edges AS e
               WHERE e.project_id = ? AND e.relation = 'contradicts'
                 AND e.target_claim_id IS NOT NULL
                 AND (e.source_claim_id IN ({marks}) OR e.target_claim_id IN ({marks}))
               ORDER BY e.created_at, e.id""",
            claim_ids,
        )
        wanted = set(claim_ids)
        others = _unique(
            [other for row in rows for other in (row["source_claim_id"], row["target_claim_id"])]
        )
        text = {
            row["id"]: row
            for row in await self._in(
                """SELECT id, content, evidence_status, stale, staleness,
                          staleness_verdict, valid_from, valid_until
                   FROM claims
                   WHERE project_id = ? AND id IN ({marks})""",
                others,
            )
        }
        result: dict[str, list[dict]] = {}
        seen: set[tuple[str, str]] = set()
        for row in rows:
            for mine, other in (
                (row["source_claim_id"], row["target_claim_id"]),
                (row["target_claim_id"], row["source_claim_id"]),
            ):
                # One entry per rival claim, even with an edge in each direction.
                if mine not in wanted or (mine, other) in seen or other not in text:
                    continue
                seen.add((mine, other))
                result.setdefault(mine, []).append(
                    {
                        "edge_id": row["id"],
                        "claim_id": other,
                        "content": text[other]["content"],
                        "evidence_status": text[other]["evidence_status"],
                        "stale": bool(text[other]["stale"]),
                        "current": bool(currentness(text[other]).get("is_current", True)),
                        "confidence": row["confidence"],
                        "created_at": row["created_at"],
                    }
                )
        return result

    async def _memberships(self, claim_ids: list[str]) -> dict[str, list[dict]]:
        rows = await self._in(
            """SELECT e.source_claim_id, ec.id, ec.label, ec.confidence,
                      ec.research_question_id
               FROM claim_edges AS e
               JOIN evidence_clusters AS ec
                 ON ec.id = e.cluster_id AND ec.project_id = e.project_id
               WHERE e.project_id = ? AND e.relation = 'member_of'
                 AND e.source_claim_id IN ({marks})
               ORDER BY ec.created_at, ec.id""",
            claim_ids,
        )
        result: dict[str, list[dict]] = {}
        for row in rows:
            items = result.setdefault(row["source_claim_id"], [])
            if all(item["id"] != row["id"] for item in items):
                items.append(
                    {
                        "id": row["id"],
                        "label": row["label"],
                        "confidence": row["confidence"],
                        "research_question_id": row["research_question_id"],
                    }
                )
        return result

    async def _review_flags(
        self, claim_ids: list[str], memberships: dict[str, list[dict]]
    ) -> dict[str, list[dict]]:
        """Open review-queue items on each claim or on a cluster it belongs to."""
        cluster_ids = _unique([c["id"] for items in memberships.values() for c in items])
        rows = await self._in(
            """SELECT id, item_type, item_id, flag, status, priority, created_at
               FROM review_queue
               WHERE project_id = ? AND status IN ('pending', 'acknowledged')
                 AND item_id IN ({marks})
               ORDER BY priority, created_at, id""",
            claim_ids + cluster_ids,
        )
        by_item: dict[str, list[dict]] = {}
        for row in rows:
            by_item.setdefault(row["item_id"], []).append(row)
        result: dict[str, list[dict]] = {}
        for claim_id in claim_ids:
            items = list(by_item.get(claim_id, []))
            for cluster in memberships.get(claim_id, []):
                items.extend(by_item.get(cluster["id"], []))
            if items:
                result[claim_id] = items
        return result

    async def _missions(
        self, run_ids: list[str], observation_ids: list[str]
    ) -> dict[str, list[dict]]:
        """Missions whose report named each run or observation (``produced``).

        A mission merely bound to the same experiment is not included: it may
        be planned, cancelled or about other runs.
        """
        result: dict[str, list[dict]] = {}
        produced = await self._in(
            """SELECT l.target_id, m.id, m.objective, m.status, m.executor_target
               FROM entity_links AS l
               JOIN missions AS m ON m.id = l.source_id AND m.project_id = l.project_id
               WHERE l.project_id = ? AND l.source_type = 'mission'
                 AND l.link_type = 'produced' AND l.target_id IN ({marks})
               ORDER BY m.created_at, m.id""",
            run_ids + observation_ids,
        )
        for row in produced:
            result.setdefault(row["target_id"], []).append(self._mission(row))
        return result

    @staticmethod
    def _mission(row: dict) -> dict:
        return {
            "id": row["id"],
            "objective": row["objective"],
            "status": row["status"],
            "executor_target": row["executor_target"],
        }
