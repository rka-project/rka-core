"""Independent audit records for executed work (issue #220)."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

# Surrounding whitespace is never meaningful here, and a blank value is not a value.
Stripped = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)]

AuditTargetType = Literal["mission", "experiment_run", "experiment_observation"]
AuditVerdict = Literal["verified", "verified_with_caveats", "disputed", "failed"]
AuditActor = Literal["brain", "executor", "pi", "llm", "web_ui", "system"]
AuditDimension = Literal[
    "reproducibility",
    "data_leakage",
    "baseline_fairness",
    "metric_correctness",
    "scope_alignment",
    "other",
]
AuditCheckStatus = Literal["pass", "warn", "fail", "not_checked"]
# What a read reports for a target: the latest verdict, or that nobody checked.
AuditStatus = Literal["unverified", "verified", "verified_with_caveats", "disputed", "failed"]


class AuditCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dimension: AuditDimension
    status: AuditCheckStatus
    note: Annotated[str, Field(max_length=4000)] | None = None


class ExecutionAuditCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_type: AuditTargetType
    target_id: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)
    ]
    auditor_actor: AuditActor
    # Free text, like a mission's executor_target: codex, claude_code, human, ...
    auditor_tool: Stripped | None = None
    verdict: AuditVerdict
    checks: list[AuditCheck] = Field(default_factory=list, max_length=50)
    evidence_locators: list[Annotated[str, Field(min_length=1, max_length=128)]] = Field(
        default_factory=list, max_length=200
    )
    summary: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20_000)
    ]


class ExecutionAudit(BaseModel):
    id: str
    project_id: str
    target_type: AuditTargetType
    target_id: str
    auditor_actor: str
    auditor_tool: str | None = None
    verdict: AuditVerdict
    checks: list[AuditCheck] = Field(default_factory=list)
    evidence_locators: list[str] = Field(default_factory=list)
    summary: str
    # Derived on every read from the provenance recorded now, never stored:
    # True when the auditor's tool differs from every recorded executor of the
    # work, False when it matches one, None when either side is not recorded.
    # Names are compared loosely and a partial match counts as the same tool,
    # so a doubtful case reads as not independent.
    independent: bool | None = None
    created_at: str


class AuditSummary(BaseModel):
    """Latest audit state of one target, attached to reads."""

    status: AuditStatus = "unverified"
    audit_id: str | None = None
    independent: bool | None = None
    audited_at: str | None = None
    audit_count: int = 0
