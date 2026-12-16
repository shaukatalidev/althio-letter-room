from typing import Literal

from pydantic import BaseModel, Field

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
