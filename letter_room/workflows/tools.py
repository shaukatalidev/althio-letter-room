"""The six tool tasks: thin Hatchet wrappers around run_tool_call. See docs/workflows.md."""

import os
from datetime import timedelta

from hatchet_sdk import Context, RateLimit

from letter_room.workflows.client import hatchet
from letter_room.workflows.models import EffectInput, ToolCallOutput, UndoInput
from letter_room.workflows.toolcall import (
    BOOK,
    BUILD,
    CANCEL_BOOKING,
    CANCEL_BUILD,
    RELEASE,
    RESERVE,
    Attempt,
    ToolSpec,
    run_tool_call,
)

SLEIGH_RATE_LIMIT_KEY = "sleigh-bookings"
SLEIGH_BOOKINGS_PER_MINUTE = int(os.environ.get("SLEIGH_BOOKINGS_PER_MINUTE", "6"))

# Retries cover faults *and* worker crashes: a reassignment after SIGKILL counts as one.
RETRIES = int(os.environ.get("TOOL_RETRIES", "12"))
BACKOFF_FACTOR = 2.0
BACKOFF_MAX = timedelta(seconds=30)

# Task timeouts sit above the client's own timeouts (8s / 30s), so ours fires first.
FAST = timedelta(seconds=15)
WORKSHOP = timedelta(seconds=45)


def _tool_task(name: str, spec: ToolSpec, input_model, timeout: timedelta, rate_limits=None):
    @hatchet.task(
        name=name,
        input_validator=input_model,
        retries=RETRIES,
        backoff_factor=BACKOFF_FACTOR,
        backoff_max=BACKOFF_MAX,
        execution_timeout=timeout,
        rate_limits=rate_limits,
    )
    async def task(input, ctx: Context) -> ToolCallOutput:
        attempt = Attempt(ctx.attempt_number, ctx.max_attempts, ctx.task_run_id)
        return await run_tool_call(ctx.lifespan, spec, input, attempt)

    return task


stockroom_reserve = _tool_task("stockroom_reserve", RESERVE, EffectInput, FAST)
workshop_build = _tool_task("workshop_build", BUILD, EffectInput, WORKSHOP)
sleigh_book = _tool_task(
    "sleigh_book",
    BOOK,
    EffectInput,
    FAST,
    rate_limits=[RateLimit(static_key=SLEIGH_RATE_LIMIT_KEY, units=1)],
)
stockroom_release = _tool_task("stockroom_release", RELEASE, UndoInput, FAST)
workshop_cancel = _tool_task("workshop_cancel", CANCEL_BUILD, UndoInput, WORKSHOP)
sleigh_cancel = _tool_task("sleigh_cancel", CANCEL_BOOKING, UndoInput, FAST)

TOOL_TASKS = [
    stockroom_reserve,
    workshop_build,
    sleigh_book,
    stockroom_release,
    workshop_cancel,
    sleigh_cancel,
]
