"""The stuck-letter sweeper's rules: restart letters whose run died.

A letter is a candidate when it has no outcome and hasn't changed for a while. It is
restarted only when its run is FAILED, CANCELLED or COMPLETED without an outcome, or it has
no run and none is queued. A QUEUED or RUNNING run is left alone: a letter waiting for an
Elf, or retrying a slow Workshop, is not stuck.

Restarting is safe because the new run reads the same frozen plan, uses the same
idempotency keys at the simulators, and the outcome is write-once. After MAX_RESTARTS the
letter is marked `stuck` for an Elf instead, so a letter that always fails can't loop.

This module has no Hatchet dependency (run statuses come in as a function), so it is tested
against the database alone. The cron task is in letter_room/workflows/sweeper.py.
"""

import logging
import os
from collections.abc import Callable
from datetime import timedelta

from psycopg import Connection
from pydantic import BaseModel

from letter_room import outbox
from letter_room.letters import letter_input

log = logging.getLogger("letter_room.sweeper")

QUIET_FOR = timedelta(seconds=int(os.environ.get("SWEEP_QUIET_S", "300")))
MAX_RESTARTS = int(os.environ.get("SWEEP_MAX_RESTARTS", "3"))
LIVE = {"QUEUED", "RUNNING"}


class SweepResult(BaseModel):
    checked: int = 0
    restarted: list[str] = []
    gave_up: list[str] = []


def sweep(
    conn: Connection,
    run_status: Callable[[str], str],
    quiet_for: timedelta = QUIET_FOR,
    max_restarts: int = MAX_RESTARTS,
) -> SweepResult:
    result = SweepResult()
    rows = conn.execute(
        """SELECT l.case_ref, l.hatchet_run_id,
                  (SELECT count(*) FROM app.events e
                    WHERE e.case_ref = l.case_ref AND e.type = 'letter.restarted') AS restarts,
                  EXISTS (SELECT 1 FROM app.outbox q
                           WHERE q.kind = 'trigger_run' AND q.sent_at IS NULL
                             AND q.payload->>'case_ref' = l.case_ref) AS queued
           FROM app.letters l
           LEFT JOIN app.outcomes o ON o.case_ref = l.case_ref
           WHERE o.case_ref IS NULL AND l.status <> 'stuck'
             AND l.updated_at < now() - %s
           ORDER BY l.received_at""",
        (quiet_for,),
    ).fetchall()
    for row in rows:
        result.checked += 1
        ref = row["case_ref"]
        if row["queued"]:
            continue  # the dispatcher will start it
        status = None
        if row["hatchet_run_id"]:
            try:
                status = run_status(row["hatchet_run_id"])
            except Exception as e:  # noqa: BLE001  can't tell: leave it for the next sweep
                log.warning("couldn't read run status for %s: %s", ref, e)
                continue
            if status in LIVE:
                continue
        with conn.transaction():
            if row["restarts"] >= max_restarts:
                _give_up(conn, ref, status, row["restarts"])
                result.gave_up.append(ref)
            else:
                _restart(conn, ref, status, row["restarts"] + 1)
                result.restarted.append(ref)
    return result


def _restart(conn: Connection, ref: str, status: str | None, n: int) -> None:
    outbox.enqueue(
        conn, "trigger_run", f"trigger_run:{ref}:restart:{n}", letter_input(conn, ref).model_dump()
    )
    conn.execute(
        """INSERT INTO app.events (case_ref, type, actor, payload)
           VALUES (%s, 'letter.restarted', 'system', jsonb_build_object('run_status', %s::text,
                   'restart', %s::int))""",
        (ref, status, n),
    )
    conn.execute(
        "UPDATE app.letters SET status_detail = %s WHERE case_ref = %s",
        (f"Restarted after its run stopped ({status or 'no run'}), try {n}", ref),
    )


def _give_up(conn: Connection, ref: str, status: str | None, restarts: int) -> None:
    detail = f"Needs an Elf: the run stopped ({status or 'no run'}) after {restarts} restarts"
    conn.execute(
        "UPDATE app.letters SET status = 'stuck', status_detail = %s WHERE case_ref = %s",
        (detail, ref),
    )
    conn.execute(
        """INSERT INTO app.events (case_ref, type, actor, payload)
           VALUES (%s, 'letter.stuck', 'system', jsonb_build_object('run_status', %s::text))""",
        (ref, status),
    )
