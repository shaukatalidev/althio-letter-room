"""Database writes made by the letter workflow. Every function is safe to run twice:
child tasks retry and the durable parent replays, so nothing here may assume it runs once.
"""

from datetime import UTC, datetime, timedelta

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from letter_room.agent.policy import POLICY_VERSION, Plan
from letter_room.agent.replies import ReplyFacts
from letter_room.agent.schema import CatalogItem, Reading
from letter_room.workflows.models import (
    ApprovalHandle,
    CloseApprovalOutput,
    FrozenPlan,
    OpenApprovalInput,
    PlanLine,
)

# Status only moves forward, so a replaying parent can't drag a letter back to 'reading'.
STATUS_RANK = {
    "received": 0,
    "reading": 1,
    "awaiting_elf": 2,
    "granting": 3,
    "stuck": 3,
    "booked": 5,
    "refused": 5,
}
_RANK_SQL = (
    "CASE status " + " ".join(f"WHEN '{s}' THEN {r}" for s, r in STATUS_RANK.items()) + " END"
)


async def event(
    conn: AsyncConnection, case_ref: str, type_: str, payload: dict, actor: str = "worker"
) -> None:
    await conn.execute(
        "INSERT INTO app.events (case_ref, type, actor, payload) VALUES (%s, %s, %s, %s)",
        (case_ref, type_, actor, Jsonb(payload)),
    )


async def advance_status(conn: AsyncConnection, case_ref: str, status: str, detail: str) -> bool:
    async with conn.transaction():
        row = await (
            await conn.execute(
                f"""UPDATE app.letters SET status = %s, status_detail = %s
                    WHERE case_ref = %s AND {_RANK_SQL} < %s RETURNING case_ref""",
                (status, detail, case_ref, STATUS_RANK[status]),
            )
        ).fetchone()
        if row:
            await event(conn, case_ref, "letter.status", {"status": status, "detail": detail})
    return row is not None


async def set_step(
    conn: AsyncConnection,
    case_ref: str,
    step: str,
    state: str,
    detail: dict | None = None,
    line_no: int = 0,
) -> None:
    finished = state in ("done", "failed", "skipped")
    await conn.execute(
        """INSERT INTO app.steps (case_ref, step, line_no, state, detail, started_at, finished_at)
           VALUES (%s, %s, %s, %s, %s, now(), CASE WHEN %s THEN now() END)
           ON CONFLICT (case_ref, step, line_no) DO UPDATE
           SET state = EXCLUDED.state,
               detail = app.steps.detail || EXCLUDED.detail,
               finished_at = EXCLUDED.finished_at""",
        (case_ref, step, line_no, state, Jsonb(detail or {}), finished),
    )


async def load_catalog(conn: AsyncConnection) -> list[CatalogItem]:
    rows = await (await conn.execute("SELECT sku, name FROM app.catalog ORDER BY sku")).fetchall()
    return [CatalogItem(**r) for r in rows]


async def save_reading_and_freeze(
    conn: AsyncConnection,
    case_ref: str,
    reading: Reading,
    plan: Plan,
    *,
    model: str,
    llm_mode: str,
    prompt_version: str,
    input_hash: str,
) -> tuple[int, FrozenPlan]:
    """Store this reading, freeze the plan if none exists yet, and return the frozen plan.
    A second reading (a retried or re-run task) is kept for history but changes nothing."""
    async with conn.transaction():
        reading_id = (
            await (
                await conn.execute(
                    """INSERT INTO app.readings (case_ref, prompt_version, model, llm_mode,
                           input_hash, output, category, grantable, confidence, reasoning_summary)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                    (
                        case_ref,
                        prompt_version,
                        model,
                        llm_mode,
                        input_hash,
                        Jsonb(reading.model_dump()),
                        reading.category,
                        reading.grantable,
                        reading.confidence,
                        reading.reasoning_summary,
                    ),
                )
            ).fetchone()
        )["id"]
        frozen = await (
            await conn.execute(
                """INSERT INTO app.plans (case_ref, reading_id, decision, policy_version, policy_rules)
                   VALUES (%s, %s, %s, %s, %s) ON CONFLICT (case_ref) DO NOTHING
                   RETURNING case_ref""",
                (
                    case_ref,
                    reading_id,
                    plan.decision,
                    POLICY_VERSION,
                    Jsonb([{"code": r.code, "why": r.why} for r in plan.rules]),
                ),
            )
        ).fetchone()
        if frozen:
            for line_no, item in enumerate(plan.items):
                await conn.execute(
                    """INSERT INTO app.plan_items (case_ref, line_no, sku, asked_for, qty)
                       VALUES (%s, %s, %s, %s, %s)""",
                    (case_ref, line_no, item.sku, item.asked_for, item.qty),
                )
            await event(
                conn,
                case_ref,
                "plan.frozen",
                {
                    "decision": plan.decision,
                    "skus": [i.sku for i in plan.items],
                    "reason": plan.reason,
                },
                actor="agent",
            )
        return reading_id, await read_plan(conn, case_ref)


async def read_plan(conn: AsyncConnection, case_ref: str) -> FrozenPlan:
    p = await (
        await conn.execute(
            "SELECT decision, policy_rules FROM app.plans WHERE case_ref = %s", (case_ref,)
        )
    ).fetchone()
    lines = await (
        await conn.execute(
            "SELECT line_no, sku, qty FROM app.plan_items WHERE case_ref = %s ORDER BY line_no",
            (case_ref,),
        )
    ).fetchall()
    return FrozenPlan(
        decision=p["decision"],
        reason="; ".join(r["why"] for r in p["policy_rules"]),
        lines=[PlanLine(**r) for r in lines],
    )


# --- approvals ---------------------------------------------------------------------------


async def open_approval(
    conn: AsyncConnection,
    inp: OpenApprovalInput,
    remind: timedelta,
    escalate: timedelta,
    deadline: timedelta,
) -> ApprovalHandle:
    """One approval per letter. A retry returns the one already there, whatever its status,
    so an Elf who answered between our insert and a retry is never asked twice."""
    async with conn.transaction():
        await conn.execute(
            "SELECT pg_advisory_xact_lock(hashtext(%s))", (f"approval:{inp.case_ref}",)
        )
        row = await (
            await conn.execute(
                """SELECT id, created_at, remind_at, escalate_at, due_at FROM app.approvals
                   WHERE case_ref = %s ORDER BY created_at LIMIT 1""",
                (inp.case_ref,),
            )
        ).fetchone()
        if row is None:
            now = datetime.now(UTC)
            row = await (
                await conn.execute(
                    """INSERT INTO app.approvals (case_ref, reason_code, question,
                           proposed_action, context, remind_at, escalate_at, due_at, created_at)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                       RETURNING id, created_at, remind_at, escalate_at, due_at""",
                    (
                        inp.case_ref,
                        inp.reason_code,
                        inp.question,
                        Jsonb(inp.proposed_action),
                        Jsonb(inp.context),
                        now + remind,
                        now + escalate,
                        now + deadline,
                        now,
                    ),
                )
            ).fetchone()
            await event(
                conn,
                inp.case_ref,
                "approval.opened",
                {
                    "approval_id": str(row["id"]),
                    "reason_code": inp.reason_code,
                    "question": inp.question,
                    "due_at": row["due_at"].isoformat(),
                },
            )
            await set_step(
                conn, inp.case_ref, "approval", "waiting", {"approval_id": str(row["id"])}
            )
    return ApprovalHandle(
        approval_id=str(row["id"]),
        **{k: row[k] for k in ("created_at", "remind_at", "escalate_at", "due_at")},
    )


async def close_approval(
    conn: AsyncConnection, approval_id: str, reason: str
) -> CloseApprovalOutput:
    """Called when a timer fires. Reminds, escalates or expires the approval, and always
    returns its real status, so an Elf who decided at the last moment still wins."""
    async with conn.transaction():
        if reason == "expire":
            row = await (
                await conn.execute(
                    """UPDATE app.approvals SET status = 'expired', decided_at = now()
                       WHERE id = %s AND status = 'open' RETURNING case_ref""",
                    (approval_id,),
                )
            ).fetchone()
            if row:
                await event(
                    conn,
                    row["case_ref"],
                    "approval.expired",
                    {"approval_id": approval_id},
                    actor="system",
                )
                await set_step(conn, row["case_ref"], "approval", "done", {"decision": "expired"})
        else:
            level = 1 if reason == "remind" else 2
            row = await (
                await conn.execute(
                    """UPDATE app.approvals SET escalation_level = %s
                       WHERE id = %s AND status = 'open' AND escalation_level < %s
                       RETURNING case_ref""",
                    (level, approval_id, level),
                )
            ).fetchone()
            if row:
                await event(
                    conn,
                    row["case_ref"],
                    {"remind": "approval.reminded", "escalate": "approval.escalated"}[reason],
                    {"approval_id": approval_id, "level": level},
                    actor="system",
                )
        cur = await (
            await conn.execute(
                "SELECT status, decided_by FROM app.approvals WHERE id = %s", (approval_id,)
            )
        ).fetchone()
    return CloseApprovalOutput(status=cur["status"], decided_by=cur["decided_by"])


# --- replies and outcomes ----------------------------------------------------------------


async def reply_facts(
    conn: AsyncConnection, case_ref: str, child_name: str, kind: str, why: str
) -> ReplyFacts:
    """What a reply may say, from the reading that froze the plan and the planned toys."""
    reading = await (
        await conn.execute(
            """SELECT r.output FROM app.plans p JOIN app.readings r ON r.id = p.reading_id
               WHERE p.case_ref = %s""",
            (case_ref,),
        )
    ).fetchone()
    toys = await (
        await conn.execute(
            """SELECT i.qty, c.name FROM app.plan_items i JOIN app.catalog c USING (sku)
               WHERE i.case_ref = %s ORDER BY i.line_no""",
            (case_ref,),
        )
    ).fetchall()
    out = reading["output"] if reading else {}
    return ReplyFacts(
        child_name=child_name,
        kind=kind,
        why=why,
        category=out.get("category"),
        refusal_reason=out.get("refusal_reason"),
        asked_for=[i["asked_for"] for i in out.get("items", [])],
        toys=[f"{t['qty']} × {t['name']}" if t["qty"] > 1 else t["name"] for t in toys],
    )


async def save_reply(
    conn: AsyncConnection,
    case_ref: str,
    kind: str,
    body: str,
    prompt_version: str | None,
    fallback: str | None = None,
) -> tuple[str, str]:
    """First reply wins. Returns the stored (kind, body)."""
    async with conn.transaction():
        row = await (
            await conn.execute(
                """INSERT INTO app.replies (case_ref, kind, body, prompt_version)
                   VALUES (%s, %s, %s, %s) ON CONFLICT (case_ref) DO NOTHING RETURNING kind""",
                (case_ref, kind, body, prompt_version),
            )
        ).fetchone()
        if row:
            payload = {"kind": kind, "prompt_version": prompt_version}
            if fallback:
                payload["fallback"] = fallback  # the model's reply broke a rule, or failed
            await event(conn, case_ref, "reply.written", payload, actor="agent")
        cur = await (
            await conn.execute(
                "SELECT kind, body FROM app.replies WHERE case_ref = %s", (case_ref,)
            )
        ).fetchone()
    return cur["kind"], cur["body"]


async def record_outcome(
    conn: AsyncConnection, case_ref: str, outcome: str, sku: str | None, detail: str
) -> str:
    """Write-once. Returns the outcome on record, which is the first one ever written."""
    async with conn.transaction():
        row = await (
            await conn.execute(
                """INSERT INTO app.outcomes (case_ref, outcome, sku) VALUES (%s, %s, %s)
                   ON CONFLICT (case_ref) DO NOTHING RETURNING outcome""",
                (case_ref, outcome, sku),
            )
        ).fetchone()
        if row:
            await event(conn, case_ref, "outcome.recorded", {"outcome": outcome, "sku": sku})
        cur = await (
            await conn.execute("SELECT outcome FROM app.outcomes WHERE case_ref = %s", (case_ref,))
        ).fetchone()
        await set_step(conn, case_ref, "finalize", "done", {"outcome": cur["outcome"]})
    await advance_status(conn, case_ref, cur["outcome"], detail)
    return cur["outcome"]
