"""Hatchet behaviour spike: answers the questions in docs/HLD.md §4.3 by experiment.

    python scripts/spikes/hatchet_spike.py worker            # run a worker
    python scripts/spikes/hatchet_spike.py trigger <mode> <tag> [--timeout S]
    python scripts/spikes/hatchet_spike.py push <tag>        # send the decision event
    python scripts/spikes/hatchet_spike.py status <run_id>

Every task execution appends a line to spike_out/<tag>.log, so the driver can
count how many times each piece of code really ran.
"""

import asyncio
import json
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from hatchet_sdk import (
    Context,
    DurableContext,
    Hatchet,
    SleepCondition,
    UserEventCondition,
    or_,
)
from pydantic import BaseModel

hatchet = Hatchet()
OUT = Path("spike_out")
OUT.mkdir(exist_ok=True)


def mark(tag: str, what: str, **kw) -> None:
    with (OUT / f"{tag}.log").open("a") as f:
        f.write(json.dumps({"t": round(time.time(), 2), "what": what, **kw}) + "\n")


class ChildIn(BaseModel):
    tag: str
    sleep_s: float = 0


class ParentIn(BaseModel):
    tag: str
    mode: str  # child | wait_input | wait_payload | wait_long
    wait_s: int = 30


@hatchet.task(name="spike_child", input_validator=ChildIn, retries=3)
async def spike_child(input: ChildIn, ctx: Context) -> dict:
    mark(input.tag, "child_start", retry_count=ctx.retry_count, run=ctx.task_run_id)
    await asyncio.sleep(input.sleep_s)
    mark(input.tag, "child_done", retry_count=ctx.retry_count)
    return {"done": True, "retry_count": ctx.retry_count}


@hatchet.durable_task(
    name="spike_parent",
    input_validator=ParentIn,
    execution_timeout=timedelta(seconds=120),
)
async def spike_parent(input: ParentIn, ctx: DurableContext) -> dict:
    mark(input.tag, "parent_invoked", invocation=ctx.invocation_count)
    if input.mode == "child":
        res = await spike_child.aio_run(
            ChildIn(tag=input.tag, sleep_s=15), child_key=f"child:{input.tag}"
        )
        mark(input.tag, "parent_got_child", res=res)
        return {"child": res}

    var = "payload" if input.mode == "wait_payload" else "input"
    res = await ctx.aio_wait_for(
        or_(
            UserEventCondition(
                "spike:decision",
                expression=f"{var}.tag == '{input.tag}'",
                readable_data_key="event",
                consider_events_since=(
                    datetime.now(UTC) - timedelta(minutes=5) if input.mode == "wait_since" else None
                ),
                scope=input.tag if input.mode == "wait_since" else None,
            ),
            SleepCondition(timedelta(seconds=input.wait_s), readable_data_key="sleep"),
        ),
        label="decision",
    )
    mark(input.tag, "parent_woke", res=str(res))
    return {"woke": str(res)}


def main(argv: list[str]) -> int:
    cmd = argv[0]
    if cmd == "worker":
        worker = hatchet.worker("spike-worker", workflows=[spike_child, spike_parent])
        worker.start()
    elif cmd == "trigger":
        mode, tag = argv[1], argv[2]
        wait_s = int(argv[4]) if len(argv) > 4 and argv[3] == "--timeout" else 30
        ref = spike_parent.run(ParentIn(tag=tag, mode=mode, wait_s=wait_s), wait_for_result=False)
        print(ref.workflow_run_id)
    elif cmd == "push":
        hatchet.events.push("spike:decision", {"tag": argv[1]}, scope=argv[1])
        print("pushed")
    elif cmd == "status":
        print(hatchet.runs.get_status(argv[1]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
