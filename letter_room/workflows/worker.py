"""The letter worker. Run with: python -m letter_room.workflows.worker"""

import os
import sys

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from letter_room.clients.sims import SimClient
from letter_room.db.conn import database_url
from letter_room.db.migrate import migrate
from letter_room.workflows.client import hatchet
from letter_room.workflows.letter import LETTER_TASKS
from letter_room.workflows.sweeper import stuck_sweeper
from letter_room.workflows.toolcall import Deps
from letter_room.workflows.tools import (
    SLEIGH_BOOKINGS_PER_MINUTE,
    SLEIGH_RATE_LIMIT_KEY,
    TOOL_TASKS,
)


async def lifespan():
    pool = AsyncConnectionPool(
        database_url(),
        kwargs={"row_factory": dict_row, "autocommit": True},
        min_size=1,
        max_size=10,
        open=False,
    )
    await pool.open()
    try:
        yield Deps(pool=pool, sims=SimClient())
    finally:
        await pool.close()


def main() -> int:
    migrate()
    hatchet.rate_limits.put(SLEIGH_RATE_LIMIT_KEY, SLEIGH_BOOKINGS_PER_MINUTE, duration="MINUTE")
    worker = hatchet.worker(
        os.environ.get("WORKER_NAME", "letter-worker"),
        slots=int(os.environ.get("WORKER_SLOTS", "50")),
        workflows=[*LETTER_TASKS, *TOOL_TASKS, stuck_sweeper],
        lifespan=lifespan,
    )
    worker.start()
    return 0


if __name__ == "__main__":
    sys.exit(main())
