"""Approvals inbox: any authenticated device may decide (the owner's own devices)."""

import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from coreassistant.agent.approvals import ApprovalError
from coreassistant.api.deps import AuthDevice, State

router = APIRouter(prefix="/api/v1", tags=["approvals"])


def actor(device) -> str:
    return f"device:{device.name}#{str(device.id)[:8]}"


class ApprovalOut(BaseModel):
    id: uuid.UUID
    run_id: uuid.UUID
    chat_id: uuid.UUID | None
    call_id: str
    tool_id: str
    risk: int
    args: dict
    reason: str
    explanation: str
    status: str
    decided_args: dict | None
    comment: str | None
    created_at: datetime
    expires_at: datetime
    decided_at: datetime | None
    title: str = ""


class DecisionIn(BaseModel):
    decision: Literal["approve", "reject"]
    args: dict | None = None  # edited arguments (approve only)
    comment: str | None = Field(default=None, max_length=1000)


@router.get("/approvals", response_model=list[ApprovalOut])
async def list_approvals(state: State, _: AuthDevice, status: str | None = Query(None),
                         limit: int = Query(100, le=500)):
    titles = {s.id: s.title for s in state.hub.specs()}
    out = []
    for r in await state.approvals.list(status, limit):
        item = ApprovalOut.model_validate(r, from_attributes=True)
        item.title = titles.get(r.tool_id, r.tool_id)
        out.append(item)
    return out


@router.post("/approvals/{approval_id}", response_model=ApprovalOut)
async def decide(approval_id: uuid.UUID, body: DecisionIn, state: State, device: AuthDevice):
    try:
        row = await state.approvals.decide(
            approval_id, approve=body.decision == "approve", by=device.id,
            args=body.args if body.decision == "approve" else None, comment=body.comment)
    except LookupError:
        raise HTTPException(404, "approval not found") from None
    except ApprovalError as e:
        raise HTTPException(409, str(e)) from None
    await state.audit.write(actor(device), "approval", target=row.tool_id, status=row.status,
                            risk=row.risk, run_id=row.run_id,
                            details={"approval_id": str(row.id), "comment": body.comment,
                                     "args_edited": body.args is not None
                                     and body.args != row.args})
    return ApprovalOut.model_validate(row, from_attributes=True)
