from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from letter_room.agent.replies import ReplyKind, ReplyWhy

Service = Literal["stockroom", "workshop", "sleigh"]


def idem_key(case_ref: str, service: str, op: str, line_no: int) -> str:
    """The one place idempotency keys are built. Tasks and the parent's child_key both use it."""
    return f"{case_ref}:{service}:{op}:{line_no}"


class EffectInput(BaseModel):
    """reserve / build / book"""

    case_ref: str = Field(min_length=1)
    line_no: int = Field(0, ge=0)
    sku: str = Field(min_length=1)
    qty: int = Field(1, ge=1)
    upstream_ref: str | None = None  # reservation id → build, build id → book


class UndoInput(BaseModel):
    """release / cancel"""

    case_ref: str = Field(min_length=1)
    line_no: int = Field(0, ge=0)
    target_ref: str = Field(min_length=1)  # the reservation, build or booking to undo


class ToolCallOutput(BaseModel):
    external_ref: str
    replayed: bool
    call_no: int
    attempt: int


# --- the letter parent -------------------------------------------------------------------

Source = Literal["pack", "eval", "manual", "api"]
Decision = Literal["grant", "refuse", "ask_elf"]


class LetterInput(BaseModel):
    case_ref: str = Field(min_length=1)
    child_name: str
    body: str
    source: Source = "api"


class PlanLine(BaseModel):
    line_no: int
    sku: str
    qty: int


class FrozenPlan(BaseModel):
    """app.plans + app.plan_items as first written. Later readings never change it."""

    decision: Decision
    reason: str
    lines: list[PlanLine]


class ApprovalSummary(BaseModel):
    approval_id: str
    status: str
    decided_by: str | None = None


class LetterResult(BaseModel):
    case_ref: str
    outcome: Literal["booked", "refused"]
    decision: Decision
    skus: list[str]
    approval: ApprovalSummary | None = None
    refs: dict[str, str] = {}


# --- agent tasks -------------------------------------------------------------------------


class ReadLetterInput(BaseModel):
    case_ref: str
    child_name: str
    body: str


class ReadLetterOutput(BaseModel):
    reading_id: int
    plan: FrozenPlan  # the frozen plan, which may come from an earlier reading


class WriteReplyInput(BaseModel):
    case_ref: str
    child_name: str
    body: str
    kind: ReplyKind
    why: ReplyWhy  # a fixed code, never internal error text: it goes to the model


class WriteReplyOutput(BaseModel):
    kind: str
    body: str
    prompt_version: str | None = None


# --- approvals ---------------------------------------------------------------------------


class OpenApprovalInput(BaseModel):
    case_ref: str
    reason_code: str
    question: str
    proposed_action: dict
    context: dict


class ApprovalHandle(BaseModel):
    approval_id: str
    created_at: datetime
    remind_at: datetime
    escalate_at: datetime
    due_at: datetime


class ElfDecision(BaseModel):
    """Payload of the `elf:decision` event, scope = case_ref. Queued only after the
    conditional UPDATE that closed the approval won, so it is authoritative."""

    approval_id: str
    case_ref: str
    decision: Literal["approved", "rejected"]
    decided_by: str
    note: str | None = None


class CloseApprovalInput(BaseModel):
    approval_id: str
    reason: Literal["remind", "escalate", "expire"]


class CloseApprovalOutput(BaseModel):
    status: Literal["open", "approved", "rejected", "expired"]
    decided_by: str | None = None


class FinalizeInput(BaseModel):
    case_ref: str
    outcome: Literal["booked", "refused"]
    sku: str | None = None
    detail: str
