"""The `letter` durable parent and the small tasks it spawns. See docs/workflows.md.

Replay rule: the parent branches only on its input and on results Hatchet recorded (child
outputs, wait results). Anything that can change between executions is read inside a
child task. The parent's own DB writes are forward-only status updates, safe to repeat.
"""

import os
from datetime import timedelta

from hatchet_sdk import (
    Context,
    DurableContext,
    EvictionPolicy,
    NonRetryableError,
    SleepCondition,
    StatusBasedIdempotencyConfig,
    UserEventCondition,
    or_,
)
from hatchet_sdk.exceptions import FailedTaskRunExceptionGroup, TaskRunError

from letter_room.agent import llm, reader
from letter_room.agent.policy import decide
from letter_room.agent.replies import ReplyKind, ReplyWhy
from letter_room.approvals import ELF_DECISION_EVENT
from letter_room.failpoints import crash_here
from letter_room.workflows import letter_db as db
from letter_room.workflows.client import hatchet
from letter_room.workflows.models import (
    ApprovalHandle,
    ApprovalSummary,
    CloseApprovalInput,
    CloseApprovalOutput,
    EffectInput,
    FinalizeInput,
    FrozenPlan,
    LetterInput,
    LetterResult,
    OpenApprovalInput,
    ReadLetterInput,
    ReadLetterOutput,
    UndoInput,
    WriteReplyInput,
    WriteReplyOutput,
    idem_key,
)
from letter_room.workflows.toolcall import Deps
from letter_room.workflows.tools import (
    sleigh_book,
    sleigh_cancel,
    stockroom_release,
    stockroom_reserve,
    workshop_build,
    workshop_cancel,
)


def _seconds(name: str, default: int) -> timedelta:
    return timedelta(seconds=int(os.environ.get(name, default)))


# An unanswered question: a reminder, then the Head Elf, then a kind "not this year".
APPROVAL_REMIND_AFTER = _seconds("APPROVAL_REMIND_AFTER_S", 2 * 3600)
APPROVAL_ESCALATE_AFTER = _seconds("APPROVAL_ESCALATE_AFTER_S", 8 * 3600)
APPROVAL_DEADLINE = _seconds("APPROVAL_DEADLINE_S", 24 * 3600)

AGENT_RETRIES = {"retries": 3, "backoff_factor": 2.0, "backoff_max": timedelta(seconds=20)}
DB_RETRIES = {"retries": 5, "backoff_factor": 2.0, "backoff_max": timedelta(seconds=10)}


# --- child tasks -------------------------------------------------------------------------


@hatchet.task(
    name="read_letter",
    input_validator=ReadLetterInput,
    execution_timeout=timedelta(seconds=60),
    **AGENT_RETRIES,
)
async def read_letter(input: ReadLetterInput, ctx: Context) -> ReadLetterOutput:
    deps: Deps = ctx.lifespan
    async with deps.pool.connection() as conn:
        await db.set_step(conn, input.case_ref, "read", "running")
        catalog = await db.load_catalog(conn)
    try:
        result = await reader.read_letter(input.child_name, input.body, catalog)
    except llm.CassetteMiss as e:
        raise NonRetryableError(str(e)) from e
    except llm.LLMCallError as e:
        if not e.retryable:
            raise NonRetryableError(str(e)) from e
        raise
    plan = decide(result.reading, {c.sku for c in catalog})
    async with deps.pool.connection() as conn:
        reading_id, frozen = await db.save_reading_and_freeze(
            conn,
            input.case_ref,
            result.reading,
            plan,
            model=result.model,
            llm_mode=result.llm_mode,
            prompt_version=result.prompt_version,
            input_hash=result.input_hash,
        )
        await db.set_step(conn, input.case_ref, "read", "done", {"reading_id": reading_id})
        await db.set_step(
            conn,
            input.case_ref,
            "decide",
            "done",
            {"decision": frozen.decision, "reason": frozen.reason},
        )
    crash_here("read_letter:after_save")
    return ReadLetterOutput(reading_id=reading_id, plan=frozen)


@hatchet.task(
    name="write_reply",
    input_validator=WriteReplyInput,
    execution_timeout=timedelta(seconds=60),
    **AGENT_RETRIES,
)
async def write_reply(input: WriteReplyInput, ctx: Context) -> WriteReplyOutput:
    deps: Deps = ctx.lifespan
    async with deps.pool.connection() as conn:
        facts = await db.reply_facts(conn, input.case_ref, input.child_name, input.kind, input.why)
        catalog = await db.load_catalog(conn)
    result = await reader.write_reply(
        facts, input.body, catalog, last_attempt=ctx.attempt_number >= ctx.max_attempts
    )
    async with deps.pool.connection() as conn:
        kind, body = await db.save_reply(
            conn, input.case_ref, input.kind, result.text, result.prompt_version, result.fallback
        )
    crash_here("write_reply:after_save")
    return WriteReplyOutput(kind=kind, body=body, prompt_version=result.prompt_version)


@hatchet.task(
    name="open_approval",
    input_validator=OpenApprovalInput,
    execution_timeout=timedelta(seconds=15),
    **DB_RETRIES,
)
async def open_approval(input: OpenApprovalInput, ctx: Context) -> ApprovalHandle:
    deps: Deps = ctx.lifespan
    async with deps.pool.connection() as conn:
        return await db.open_approval(
            conn, input, APPROVAL_REMIND_AFTER, APPROVAL_ESCALATE_AFTER, APPROVAL_DEADLINE
        )


@hatchet.task(
    name="close_approval",
    input_validator=CloseApprovalInput,
    execution_timeout=timedelta(seconds=15),
    **DB_RETRIES,
)
async def close_approval(input: CloseApprovalInput, ctx: Context) -> CloseApprovalOutput:
    deps: Deps = ctx.lifespan
    async with deps.pool.connection() as conn:
        return await db.close_approval(conn, input.approval_id, input.reason)


@hatchet.task(
    name="finalize_letter",
    input_validator=FinalizeInput,
    execution_timeout=timedelta(seconds=15),
    **DB_RETRIES,
)
async def finalize_letter(input: FinalizeInput, ctx: Context) -> FinalizeInput:
    deps: Deps = ctx.lifespan
    async with deps.pool.connection() as conn:
        outcome = await db.record_outcome(
            conn, input.case_ref, input.outcome, input.sku, input.detail
        )
    crash_here("finalize:after_outcome")
    return input.model_copy(update={"outcome": outcome})


# --- the parent --------------------------------------------------------------------------


@hatchet.durable_task(
    name="letter",
    input_validator=LetterInput,
    idempotency=StatusBasedIdempotencyConfig(
        key_expression="input.case_ref", fallback_ttl=timedelta(days=7)
    ),
    # Includes time spent waiting for an Elf (measured, docs/workflows.md spike 1a).
    execution_timeout=APPROVAL_DEADLINE + timedelta(hours=6),
    retries=0,  # recovery is replay; the children do the retrying
    eviction_policy=EvictionPolicy(ttl=timedelta(minutes=5)),
)
async def letter(input: LetterInput, ctx: DurableContext) -> LetterResult:
    ref = input.case_ref
    await _status(ctx, ref, "reading", "Reading the letter")
    read = await read_letter.aio_run(
        ReadLetterInput(case_ref=ref, child_name=input.child_name, body=input.body),
        child_key=f"read:{ref}",
    )
    plan = read.plan
    approval: ApprovalSummary | None = None

    if plan.decision == "refuse":
        return await _refuse(input, plan, "refusal", "policy", plan.reason)

    if plan.decision == "ask_elf":
        await _status(ctx, ref, "awaiting_elf", f"Waiting for an Elf: {plan.reason}")
        handle = await open_approval.aio_run(_question(input, plan), child_key=f"approval:{ref}")
        status, decided_by = await _wait_for_elf(ctx, ref, handle)
        approval = ApprovalSummary(
            approval_id=handle.approval_id, status=status, decided_by=decided_by
        )
        if status == "expired":
            return await _refuse(
                input, plan, "need_more_time", "no_answer", "no Elf answered in time", approval
            )
        if status != "approved" or not plan.lines:
            return await _refuse(
                input, plan, "refusal", "elf_declined", f"an Elf said {status}", approval
            )

    await _status(ctx, ref, "granting", "Making the toy")
    crash_here("letter:before_effects")
    refs: dict[str, str] = {}
    done: list[tuple[int, str, str]] = []  # (line_no, step, external_ref) for compensation
    try:
        for line in plan.lines:
            effect = {"case_ref": ref, "line_no": line.line_no, "sku": line.sku, "qty": line.qty}
            r = await stockroom_reserve.aio_run(
                EffectInput(**effect),
                child_key=idem_key(ref, "stockroom", "reserve", line.line_no),
            )
            done.append((line.line_no, "reserve", r.external_ref))
            b = await workshop_build.aio_run(
                EffectInput(**effect, upstream_ref=r.external_ref),
                child_key=idem_key(ref, "workshop", "build", line.line_no),
            )
            done.append((line.line_no, "build", b.external_ref))
            k = await sleigh_book.aio_run(
                EffectInput(**effect, upstream_ref=b.external_ref),
                child_key=idem_key(ref, "sleigh", "book", line.line_no),
            )
            done.append((line.line_no, "book", k.external_ref))
            refs.update(
                {
                    f"reservation:{line.line_no}": r.external_ref,
                    f"build:{line.line_no}": b.external_ref,
                    f"booking:{line.line_no}": k.external_ref,
                }
            )
    except (FailedTaskRunExceptionGroup, TaskRunError) as e:
        # A step failed for good (a rejection, or retries used up). Undo what we know was
        # done, newest first, then tell the child kindly. Undo tasks use their own keys.
        await _compensate(ref, done)
        return await _refuse(
            input,
            plan,
            "refusal",
            "workshop_failed",
            f"the Workshop couldn't finish: {e}"[:300],
            approval,
        )

    skus = [line.sku for line in plan.lines]
    await finalize_letter.aio_run(
        FinalizeInput(case_ref=ref, outcome="booked", sku=",".join(skus), detail="On the sleigh"),
        child_key=f"finalize:{ref}",
    )
    # Written only once the Sleigh has committed, so it can't promise what didn't happen.
    try:
        await write_reply.aio_run(_reply(input, "confirmation", "booked"), child_key=f"reply:{ref}")
    except (FailedTaskRunExceptionGroup, TaskRunError):
        pass  # the wish is booked either way; a missing note never undoes it
    return LetterResult(
        case_ref=ref,
        outcome="booked",
        decision=plan.decision,
        skus=skus,
        approval=approval,
        refs=refs,
    )


UNDO = {"reserve": stockroom_release, "build": workshop_cancel, "book": sleigh_cancel}
UNDO_SERVICE = {
    "reserve": ("stockroom", "release"),
    "build": ("workshop", "cancel"),
    "book": ("sleigh", "cancel"),
}


async def _compensate(ref: str, done: list[tuple[int, str, str]]) -> None:
    for line_no, step, external_ref in reversed(done):
        service, op = UNDO_SERVICE[step]
        await UNDO[step].aio_run(
            UndoInput(case_ref=ref, line_no=line_no, target_ref=external_ref),
            child_key=idem_key(ref, service, op, line_no),
        )


async def _refuse(
    input: LetterInput,
    plan: FrozenPlan,
    kind: ReplyKind,
    why: ReplyWhy,
    reason: str,
    approval: ApprovalSummary | None = None,
) -> LetterResult:
    """`why` goes to the reply writer; `reason` is the internal detail kept for the desk."""
    ref = input.case_ref
    await write_reply.aio_run(_reply(input, kind, why), child_key=f"reply:{ref}")
    await finalize_letter.aio_run(
        FinalizeInput(case_ref=ref, outcome="refused", detail=f"Kindly refused: {reason}"),
        child_key=f"finalize:{ref}",
    )
    return LetterResult(
        case_ref=ref, outcome="refused", decision=plan.decision, skus=[], approval=approval
    )


def _reply(input: LetterInput, kind: ReplyKind, why: ReplyWhy) -> WriteReplyInput:
    return WriteReplyInput(
        case_ref=input.case_ref, child_name=input.child_name, body=input.body, kind=kind, why=why
    )


def _question(input: LetterInput, plan: FrozenPlan) -> OpenApprovalInput:
    if plan.lines:
        wish = ", ".join(f"{line.qty} × {line.sku}" for line in plan.lines)
        question = f"Grant {wish} for {input.child_name}?"
        action = {"kind": "grant", "lines": [line.model_dump() for line in plan.lines]}
    else:
        question = f"Please read {input.child_name}'s letter. Nothing will be built."
        action = {"kind": "reply_only"}
    return OpenApprovalInput(
        case_ref=input.case_ref,
        reason_code=plan.reason.split(";")[0][:80] or "ask_elf",
        question=question,
        proposed_action=action,
        context={"child_name": input.child_name, "body": input.body, "reason": plan.reason},
    )


async def _wait_for_elf(ctx: DurableContext, ref: str, h: ApprovalHandle) -> tuple[str, str | None]:
    """Wait for `elf:decision`, waking at each rung of the ladder. Durations come from the
    recorded handle, so a replay registers the same waits."""
    ladder = [
        ("remind", h.remind_at - h.created_at),
        ("escalate", h.escalate_at - h.remind_at),
        ("expire", h.due_at - h.escalate_at),
    ]
    for rung, wait in ladder:
        res = await ctx.aio_wait_for(
            or_(
                UserEventCondition(
                    event_key=ELF_DECISION_EVENT,
                    expression=f"input.approval_id == '{h.approval_id}'",
                    scope=ref,
                    consider_events_since=h.created_at,
                    readable_data_key="decision",
                ),
                SleepCondition(max(wait, timedelta(seconds=1)), readable_data_key="timer"),
            ),
            label=f"elf:{rung}",
            signal_key=f"approval:{h.approval_id}:{rung}",
        )
        payload = _event_payload(res)
        if payload:
            return payload["decision"], payload.get("decided_by")
        closed = await close_approval.aio_run(
            CloseApprovalInput(approval_id=h.approval_id, reason=rung),
            child_key=f"close:{h.approval_id}:{rung}",
        )
        if closed.status != "open":
            return closed.status, closed.decided_by
    return "expired", None


def _event_payload(results: list) -> dict | None:
    for r in results:
        inner = getattr(r, "result", r)
        payload = getattr(inner, "payload", None)
        if isinstance(payload, dict) and "decision" in payload:
            return payload
    return None


async def _status(ctx: DurableContext, ref: str, status: str, detail: str) -> None:
    deps: Deps = ctx.lifespan
    async with deps.pool.connection() as conn:
        await db.advance_status(conn, ref, status, detail)


LETTER_TASKS = [letter, read_letter, write_reply, open_approval, close_approval, finalize_letter]
