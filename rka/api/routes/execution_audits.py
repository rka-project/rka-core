"""Project-scoped execution audit endpoints (append-only)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query

from rka.api.deps import get_scoped_execution_audit_service
from rka.models.execution_audit import (
    AuditTargetType,
    AuditVerdict,
    ExecutionAudit,
    ExecutionAuditCreate,
)
from rka.services.execution_audits import AuditTargetNotFoundError, ExecutionAuditService

router = APIRouter()


@router.post("/execution-audits", response_model=ExecutionAudit, status_code=201)
async def record_execution_audit(
    data: ExecutionAuditCreate,
    svc: ExecutionAuditService = Depends(get_scoped_execution_audit_service),
):
    try:
        return await svc.record(data)
    except AuditTargetNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/execution-audits", response_model=list[ExecutionAudit])
async def list_execution_audits(
    target_type: AuditTargetType | None = None,
    target_id: str | None = None,
    verdict: AuditVerdict | None = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    svc: ExecutionAuditService = Depends(get_scoped_execution_audit_service),
):
    return await svc.list(
        target_type=target_type,
        target_id=target_id,
        verdict=verdict,
        limit=limit,
        offset=offset,
    )


@router.get("/execution-audits/{audit_id}", response_model=ExecutionAudit)
async def get_execution_audit(
    audit_id: str,
    svc: ExecutionAuditService = Depends(get_scoped_execution_audit_service),
):
    audit = await svc.get(audit_id)
    if audit is None:
        raise HTTPException(404, f"Execution audit {audit_id} not found")
    return audit
