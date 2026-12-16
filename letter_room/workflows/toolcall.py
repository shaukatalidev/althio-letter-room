"""The core of every tool task: one simulator call, recorded, with its failure mapped
to what Hatchet should do next. Kept free of the Hatchet client so it can be tested alone.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from hatchet_sdk import NonRetryableError, RetryAfterError
from psycopg_pool import AsyncConnectionPool

from letter_room.clients.sims import (
    SimClient,
    SimRateLimited,
    SimRejected,
    SimTimeout,
    SimUnavailable,
)
from letter_room.workflows.models import EffectInput, ToolCallOutput, UndoInput, idem_key
from letter_room.workflows.recording import finish_attempt, start_attempt


@dataclass(frozen=True)
class ToolSpec:
    service: str
    op: str
    step: str  # app.steps.step
    id_field: str  # where the simulator puts the reference we return


RESERVE = ToolSpec("stockroom", "reserve", "reserve", "reservation_id")
BUILD = ToolSpec("workshop", "build", "build", "build_id")
BOOK = ToolSpec("sleigh", "book", "book", "booking_id")
RELEASE = ToolSpec("stockroom", "release", "release", "reservation_id")
CANCEL_BUILD = ToolSpec("workshop", "cancel", "cancel_build", "build_id")
CANCEL_BOOKING = ToolSpec("sleigh", "cancel", "cancel_booking", "booking_id")

UPSTREAM_FIELD = {"build": "reservation_ref", "book": "build_ref"}


@dataclass
class Deps:
    """What a worker shares with its tasks (the Hatchet worker lifespan yields this)."""

    pool: AsyncConnectionPool
    sims: SimClient


@dataclass
class Attempt:
    number: int
    max_attempts: int
    task_run_id: str | None = None

    @property
    def is_last(self) -> bool:
        return self.number >= self.max_attempts


def payload_for(spec: ToolSpec, input: EffectInput | UndoInput) -> dict:
    if isinstance(input, UndoInput):
        return {"case_ref": input.case_ref, spec.id_field: input.target_ref}
    body = {"case_ref": input.case_ref, "sku": input.sku, "qty": input.qty}
    if spec.op in UPSTREAM_FIELD and input.upstream_ref:
        body[UPSTREAM_FIELD[spec.op]] = input.upstream_ref
    return body


async def run_tool_call(
    deps: Deps, spec: ToolSpec, input: EffectInput | UndoInput, attempt: Attempt
) -> ToolCallOutput:
    key = idem_key(input.case_ref, spec.service, spec.op, input.line_no)
    async with deps.pool.connection() as conn:
        tool_call_id = await start_attempt(
            conn,
            case_ref=input.case_ref,
            step=spec.step,
            line_no=input.line_no,
            service=spec.service,
            op=spec.op,
            idem_key=key,
            attempt=attempt.number,
            task_run_id=attempt.task_run_id,
        )

    async def finish(state: str, step_state: str, **kw) -> None:
        async with deps.pool.connection() as conn:
            await finish_attempt(conn, tool_call_id, state=state, step_state=step_state, **kw)

    retry_state = "failed" if attempt.is_last else "retrying"
    try:
        result = await deps.sims.call(spec.service, spec.op, payload_for(spec, input), key)
    except SimRateLimited as e:
        await finish(
            "rate_limited",
            retry_state,
            http_status=e.status,
            error_code=e.code,
            error_message=str(e),
            next_retry_at=datetime.now(UTC) + timedelta(seconds=e.retry_after),
        )
        raise RetryAfterError(str(e), after=timedelta(seconds=e.retry_after)) from e
    except SimRejected as e:
        await finish(
            "rejected", "failed", http_status=e.status, error_code=e.code, error_message=str(e)
        )
        raise NonRetryableError(f"{spec.service} {spec.op} rejected: {e}") from e
    except SimTimeout as e:
        await finish(
            "timeout", retry_state, http_status=e.status, error_code=e.code, error_message=str(e)
        )
        raise
    except SimUnavailable as e:
        await finish(
            "error", retry_state, http_status=e.status, error_code=e.code, error_message=str(e)
        )
        raise
    except Exception as e:  # a bug on our side: record it, let Hatchet retry
        await finish("error", retry_state, error_code="worker_error", error_message=repr(e))
        raise

    external_ref = result.data[spec.id_field]
    await finish(
        "replayed" if result.replayed else "ok",
        "done",
        latency_ms=result.latency_ms,
        http_status=result.status,
        external_ref=external_ref,
    )
    return ToolCallOutput(
        external_ref=external_ref,
        replayed=result.replayed,
        call_no=result.call_no,
        attempt=attempt.number,
    )
