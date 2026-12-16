"""What the Elf's desk reads about tool calls: one app.tool_calls row per attempt,
the step's state in app.steps, and an app.events row (→ NOTIFY → SSE) for each change.
"""

from datetime import datetime

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

# step state while the task is between attempts or done
STEP_STATE = {"running", "retrying", "done", "failed"}


async def start_attempt(
    conn: AsyncConnection,
    *,
    case_ref: str,
    step: str,
    line_no: int,
    service: str,
    op: str,
    idem_key: str,
    attempt: int,
    task_run_id: str | None,
) -> int:
    """Open an attempt. Any attempt for this key still 'in_flight' died with its worker."""
    async with conn.transaction():
        await conn.execute(
            """UPDATE app.tool_calls SET state = 'abandoned', finished_at = now()
               WHERE idem_key = %s AND state = 'in_flight'""",
            (idem_key,),
        )
        await conn.execute(
            """INSERT INTO app.steps (case_ref, step, line_no, state, attempts, started_at)
               VALUES (%s, %s, %s, 'running', %s, now())
               ON CONFLICT (case_ref, step, line_no) DO UPDATE
               SET state = 'running', attempts = GREATEST(app.steps.attempts, EXCLUDED.attempts),
                   started_at = COALESCE(app.steps.started_at, now()), finished_at = NULL""",
            (case_ref, step, line_no, attempt),
        )
        tool_call_id = (
            await (
                await conn.execute(
                    """INSERT INTO app.tool_calls (case_ref, step, line_no, service, op, idem_key,
                           attempt, hatchet_task_run_id)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                    (case_ref, step, line_no, service, op, idem_key, attempt, task_run_id),
                )
            ).fetchone()
        )["id"]
        await _event(
            conn,
            case_ref,
            "tool_call.started",
            {
                "tool_call_id": tool_call_id,
                "step": step,
                "service": service,
                "op": op,
                "attempt": attempt,
            },
        )
    return tool_call_id


async def finish_attempt(
    conn: AsyncConnection,
    tool_call_id: int,
    *,
    state: str,
    step_state: str,
    latency_ms: int | None = None,
    http_status: int | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
    next_retry_at: datetime | None = None,
    external_ref: str | None = None,
) -> None:
    assert step_state in STEP_STATE
    async with conn.transaction():
        row = await (
            await conn.execute(
                """UPDATE app.tool_calls
                   SET state = %s, http_status = %s, error_code = %s, error_message = %s,
                       latency_ms = %s, next_retry_at = %s, finished_at = now()
                   WHERE id = %s
                   RETURNING case_ref, step, line_no, idem_key, service, op, attempt""",
                (
                    state,
                    http_status,
                    error_code,
                    error_message,
                    latency_ms,
                    next_retry_at,
                    tool_call_id,
                ),
            )
        ).fetchone()
        if state == "replayed":
            # An earlier attempt timed out, yet the service already had our request:
            # its answer was lost after it committed. Say so on the desk.
            await conn.execute(
                """UPDATE app.tool_calls SET state = 'lost_response'
                   WHERE idem_key = %s AND state = 'timeout' AND id < %s""",
                (row["idem_key"], tool_call_id),
            )
        await conn.execute(
            """UPDATE app.steps
               SET state = %s,
                   external_ref = COALESCE(%s, external_ref),
                   last_error = CASE WHEN %s IN ('done') THEN NULL ELSE COALESCE(%s, last_error) END,
                   finished_at = CASE WHEN %s IN ('done', 'failed') THEN now() END
               WHERE case_ref = %s AND step = %s AND line_no = %s""",
            (
                step_state,
                external_ref,
                step_state,
                error_message,
                step_state,
                row["case_ref"],
                row["step"],
                row["line_no"],
            ),
        )
        await _event(
            conn,
            row["case_ref"],
            "tool_call.finished",
            {
                "tool_call_id": tool_call_id,
                "step": row["step"],
                "service": row["service"],
                "op": row["op"],
                "attempt": row["attempt"],
                "state": state,
                "step_state": step_state,
                "error_code": error_code,
            },
        )


async def _event(conn: AsyncConnection, case_ref: str, type_: str, payload: dict) -> None:
    await conn.execute(
        "INSERT INTO app.events (case_ref, type, actor, payload) VALUES (%s, %s, 'worker', %s)",
        (case_ref, type_, Jsonb(payload)),
    )
