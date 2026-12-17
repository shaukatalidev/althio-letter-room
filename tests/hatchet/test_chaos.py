"""A seeded chaos loop: many letters at once, two workers, and a killer that SIGKILLs a random
worker every few seconds. Afterwards every letter must have exactly one outcome that its
effects match. Opt-in (a few minutes):

    pytest -m chaos                       # or -m crash
    CHAOS_SEED=1234 CHAOS_KILLS=8 pytest -m chaos

The seed is printed, so a failing run can be repeated with the same kills. The kill times
depend on the seed, but what each kill hits also depends on timing, so a repeat is close,
not identical. A kill counts as a retry (spike 4), so a letter can use up its retries; the
stuck-letter sweeper restarts it, as it would in production.
"""

import os
import random
import threading
import time
import uuid
from datetime import timedelta

import httpx
import pytest

from letter_room import approvals
from letter_room.db.conn import connect
from letter_room.devstack import SupervisedWorker
from letter_room.letters import submit_letter
from letter_room.sweeper import sweep

from .conftest import CATALOG
from .test_letter import net_effects, one

pytestmark = [pytest.mark.hatchet, pytest.mark.crash, pytest.mark.chaos]

LETTERS = [
    ("Ada", "A blue kite please"),
    ("Ben", "Dear Santa, a blue kite please!"),
    ("Cy", "I want a real live dragon"),
    ("Dot", "Please may I have two toy drums, one for my brother"),
    ("Eve", "A toy drum please"),
    ("Fin", "Something cool please"),
    ("Gus", "Can I have a blue kite? Thank you Santa"),
    ("Hal", "I would like a real unicorn that flies"),
]


def chaos_seed() -> int:
    return int(os.environ.get("CHAOS_SEED") or random.SystemRandom().randrange(1, 10**6))


@pytest.fixture
def two_workers(worker, tmp_path):
    """Swap the session's single worker for two supervised ones, restarted when killed."""
    worker.stop()
    workers = [SupervisedWorker(f"chaos-{i}", worker.env, tmp_path) for i in (1, 2)]
    for w in workers:
        w.start()
    yield workers
    for w in workers:
        w.stop()
    worker.start()


class Loop(threading.Thread):
    """Runs `step` every `every` seconds until stopped."""

    def __init__(self, step, every: float) -> None:
        super().__init__(daemon=True)
        self.step, self.every, self.stopped = step, every, threading.Event()
        self.errors: list[Exception] = []

    def run(self) -> None:
        while not self.stopped.wait(self.every):
            try:
                if self.step() is False:
                    return
            except Exception as e:  # noqa: BLE001  keep going; reported at the end
                self.errors.append(e)


def slow_every_call(sim_urls, rng) -> None:
    """Every simulator call takes 0.3-1.5s (under the 2s client timeout), so the kills land in the middle of real work."""
    for service, url in sim_urls.items():
        faults = [
            {
                "id": f"slow-{service}-{n}",
                "service": service,
                "call": n,
                "fault": "slow",
                "params": {"delay_s": round(rng.uniform(0.3, 1.5), 2)},
            }
            for n in range(1, 60)
        ]
        httpx.post(
            url + "/admin/reset", json={"catalog": CATALOG, "faults": faults}, timeout=10
        ).raise_for_status()


def test_chaos(two_workers, dispatcher, db_url, sim_urls, new_letter):
    from letter_room.workflows.client import hatchet

    seed = chaos_seed()
    kills_wanted = int(os.environ.get("CHAOS_KILLS", "6"))
    rng = random.Random(seed)
    print(f"\nCHAOS_SEED={seed} CHAOS_KILLS={kills_wanted}")

    new_letter("unused")  # seeds the catalog
    slow_every_call(sim_urls, rng)
    run = uuid.uuid4().hex[:4].upper()
    refs = [f"NP-C{run}{i}" for i in range(len(LETTERS))]

    kills: list[tuple[float, str]] = []
    started = time.monotonic()
    next_kill = [started + rng.uniform(2, 6)]

    def kill():
        if len(kills) >= kills_wanted:
            return False
        if time.monotonic() < next_kill[0]:
            return None
        live = [w for w in two_workers if w.proc and w.proc.poll() is None]
        if live:
            victim = rng.choice(live)
            victim.proc.kill()
            kills.append((round(time.monotonic() - started, 1), victim.name))
        next_kill[0] = time.monotonic() + rng.uniform(2, 6)
        return None

    def approve():
        with connect(db_url) as conn:
            rows = conn.execute(
                "SELECT id FROM app.approvals WHERE case_ref = ANY(%s) AND status = 'open'",
                (refs,),
            ).fetchall()
            for r in rows:
                approvals.decide(conn, str(r["id"]), "approved", "chaos-elf")

    restarted: list[str] = []

    def sweeper():
        with connect(db_url, autocommit=True) as conn:
            result = sweep(conn, hatchet.runs.get_status, quiet_for=timedelta(seconds=10))
        restarted.extend(r for r in result.restarted if r in refs)

    loops = [Loop(kill, 0.5), Loop(approve, 1), Loop(sweeper, 10)]
    for loop in loops:
        loop.start()
    try:
        # Letters arrive while the killer is at work, not all before it starts.
        with connect(db_url, autocommit=True) as conn:
            for ref, (child, body) in zip(refs, LETTERS, strict=True):
                submit_letter(conn, ref, child, body, "manual")
                time.sleep(rng.uniform(0.5, 3))
        deadline = time.monotonic() + 420
        while time.monotonic() < deadline:
            done = one(
                db_url, "SELECT count(*) AS n FROM app.outcomes WHERE case_ref = ANY(%s)", refs
            )["n"]
            if done == len(refs) and len(kills) >= kills_wanted:
                break
            time.sleep(1)
        time.sleep(5)  # let the confirmations that follow a booking land
    finally:
        for loop in loops:
            loop.stopped.set()

    print(f"kills: {kills}")
    print(f"sweeper restarted: {restarted}")
    print(f"worker deaths: {[w.deaths for w in two_workers]}")
    problems = check_letters(db_url, refs)
    hits = interrupted_work(db_url, refs)
    print(f"interrupted: {hits}")
    errors = [e for loop in loops for e in loop.errors]
    assert not errors, errors
    assert len(kills) == kills_wanted, "the run ended before all kills happened"
    assert not problems, f"CHAOS_SEED={seed}\n" + "\n".join(problems)
    assert sum(hits.values()), "no kill interrupted any work: the run proved nothing"


def interrupted_work(db_url, refs) -> dict[str, int]:
    """Evidence that kills landed mid-letter, not on idle workers."""
    with connect(db_url) as conn:
        calls = conn.execute(
            """SELECT count(*) AS n FROM app.tool_calls
               WHERE case_ref = ANY(%s) AND state = 'abandoned'""",
            (refs,),
        ).fetchone()["n"]
        rereads = conn.execute(
            """SELECT coalesce(sum(n - 1), 0) AS n FROM (SELECT count(*) AS n FROM app.readings
               WHERE case_ref = ANY(%s) GROUP BY case_ref) q""",
            (refs,),
        ).fetchone()["n"]
        # A letter takes a few seconds; one that took 20s+ waited for Hatchet to hand a
        # killed worker's tasks on (~30s), so a kill landed while it was running.
        delayed = conn.execute(
            """SELECT count(*) AS n FROM app.letters l JOIN app.outcomes o USING (case_ref)
               WHERE l.case_ref = ANY(%s) AND o.recorded_at - l.received_at > interval '20s'""",
            (refs,),
        ).fetchone()["n"]
    return {
        "letters delayed by a kill": delayed,
        "tool calls abandoned": calls,
        "letters read again": int(rereads),
    }


def check_letters(db_url, refs) -> list[str]:
    problems = []
    with connect(db_url) as conn:
        for ref in refs:
            out = conn.execute(
                "SELECT outcome FROM app.outcomes WHERE case_ref = %s", (ref,)
            ).fetchone()
            qty = conn.execute(
                "SELECT coalesce(sum(qty), 0) AS q FROM app.plan_items WHERE case_ref = %s",
                (ref,),
            ).fetchone()["q"]
            ev = {
                r["type"]: r["n"]
                for r in conn.execute(
                    """SELECT type, count(*) AS n FROM app.events WHERE case_ref = %s
                       AND type IN ('outcome.recorded', 'reply.written') GROUP BY type""",
                    (ref,),
                ).fetchall()
            }
            in_flight = conn.execute(
                """SELECT count(*) AS n FROM app.tool_calls
                   WHERE case_ref = %s AND state = 'in_flight'""",
                (ref,),
            ).fetchone()["n"]
            reply = conn.execute(
                "SELECT kind FROM app.replies WHERE case_ref = %s", (ref,)
            ).fetchone()
            net = net_effects(db_url, ref)
            outcome = out and out["outcome"]
            print(f"  {ref}: {outcome}, net {net}, reply {reply and reply['kind']}")
            if not outcome:
                problems.append(f"{ref}: no outcome")
                continue
            want = (qty, qty, qty) if outcome == "booked" else (0, 0, 0)
            if net != want:
                problems.append(f"{ref}: {outcome} but the simulators show {net}, want {want}")
            if ev.get("outcome.recorded") != 1:
                problems.append(f"{ref}: {ev.get('outcome.recorded')} outcomes recorded")
            if ev.get("reply.written", 0) > 1:
                problems.append(f"{ref}: {ev['reply.written']} replies written")
            if outcome == "refused" and not reply:
                problems.append(f"{ref}: refused without a reply")  # written before the outcome
            if in_flight:
                problems.append(f"{ref}: {in_flight} tool calls left in flight")
    return problems
