"""The stuck-letter sweeper as a Hatchet cron (every 5 minutes). Rules: letter_room/sweeper.py."""

import os
from datetime import timedelta

from hatchet_sdk import Context
from pydantic import BaseModel

from letter_room.db.conn import connect
from letter_room.sweeper import SweepResult, sweep
from letter_room.workflows.client import hatchet

SWEEP_CRON = os.environ.get("SWEEP_CRON", "*/5 * * * *")


class SweepInput(BaseModel):
    pass


@hatchet.task(
    name="stuck_sweeper",
    input_validator=SweepInput,
    on_crons=[SWEEP_CRON],
    execution_timeout=timedelta(minutes=2),
)
def stuck_sweeper(input: SweepInput, ctx: Context) -> SweepResult:
    with connect(autocommit=True) as conn:
        result = sweep(conn, hatchet.runs.get_status)
    ctx.log(f"checked {result.checked}, restarted {result.restarted}, gave up {result.gave_up}")
    return result
