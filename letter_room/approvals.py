"""An Elf answers an approval. Used by the API, the pack runner and tests.

The database decides who wins: a conditional UPDATE that only an open approval passes.
Only the winner queues `elf:decision`, in the same transaction, through the outbox, so a
crash after the commit can't lose the push. Even if it were lost, the letter would still
find out at its next timer, because close_approval reads the approval's real status.
"""

from dataclasses import dataclass

from psycopg import Connection
from psycopg.types.json import Jsonb

from letter_room import outbox
from letter_room.workflows.models import ElfDecision

ELF_DECISION_EVENT = "elf:decision"


@dataclass
class DecideResult:
    won: bool  # False: someone else decided first, or the approval expired
    status: str
    decided_by: str | None
    decided_at: str | None


def decide(
    conn: Connection,
    approval_id: str,
    decision: str,
    decided_by: str,
    note: str | None = None,
) -> DecideResult:
    assert decision in ("approved", "rejected")
    with conn.transaction():
        row = conn.execute(
            """UPDATE app.approvals
               SET status = %s, decided_by = %s, decided_at = now(), note = %s
               WHERE id = %s AND status = 'open'
               RETURNING case_ref, status, decided_by, decided_at""",
            (decision, decided_by, note, approval_id),
        ).fetchone()
        if row:
            conn.execute(
                """INSERT INTO app.events (case_ref, type, actor, payload)
                   VALUES (%s, 'approval.decided', %s, %s)""",
                (
                    row["case_ref"],
                    f"elf:{decided_by}",
                    Jsonb({"approval_id": approval_id, "decision": decision, "note": note}),
                ),
            )
            conn.execute(
                """UPDATE app.steps SET state = 'done', finished_at = now(),
                       detail = detail || %s
                   WHERE case_ref = %s AND step = 'approval'""",
                (Jsonb({"decision": decision, "decided_by": decided_by}), row["case_ref"]),
            )
            payload = ElfDecision(
                approval_id=approval_id,
                case_ref=row["case_ref"],
                decision=decision,
                decided_by=decided_by,
                note=note,
            )
            outbox.enqueue(
                conn,
                "push_event",
                f"push_event:{ELF_DECISION_EVENT}:{approval_id}",
                {"key": ELF_DECISION_EVENT, "data": payload.model_dump(), "scope": row["case_ref"]},
            )
        else:
            row = conn.execute(
                """SELECT case_ref, status, decided_by, decided_at FROM app.approvals
                   WHERE id = %s""",
                (approval_id,),
            ).fetchone()
            if row is None:
                raise LookupError(f"no approval {approval_id}")
            return DecideResult(
                False,
                row["status"],
                row["decided_by"],
                row["decided_at"] and row["decided_at"].isoformat(),
            )

    return DecideResult(True, decision, decided_by, row["decided_at"].isoformat())
