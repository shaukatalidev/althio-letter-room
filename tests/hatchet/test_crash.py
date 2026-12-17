"""Kill the worker at every point where something has just committed, and check each letter
still happens exactly once: the simulators' own effect records net out to the outcome, one
outcome is ever recorded, and one reply is ever written.

Kills come from two places: the simulators' `kill_worker_after_commit` fault (the worker
dies right after a Stockroom, Workshop or Sleigh call commits), and failpoints inside our
own tasks (letter_room/failpoints.py). Each kill costs ~30s while Hatchet notices the
worker is gone and hands its tasks on (docs/workflows.md, spike 4).

    pytest -m crash      # these, plus the chaos loop (test_chaos.py)
    pytest -m engine     # restarts hatchet-lite too (test_engine_restart.py)
"""

import httpx
import pytest

from letter_room import approvals
from letter_room.db.conn import connect

from .test_intake_and_sweeper import wait_for
from .test_letter import letter_input, net_effects, one, wait_for_approval

pytestmark = [pytest.mark.hatchet, pytest.mark.crash]

KITE = "A blue kite please"
DRUMS = "Please may I have two toy drums, one for my brother"
DRAGON = "I want a real live dragon"


@pytest.fixture
def wf(worker):
    from letter_room.workflows import letter  # imported after the test namespace is set

    return letter


@pytest.fixture
def failpoint(worker):
    yield worker.arm_failpoint
    worker.disarm_failpoint()  # a failpoint that never fired mustn't catch the next test


def count(db_url, sql, *args) -> int:
    return one(db_url, f"SELECT count(*) AS n FROM ({sql}) q", *args)["n"]


def events(db_url, ref, type_):
    return count(db_url, "SELECT 1 FROM app.events WHERE case_ref = %s AND type = %s", ref, type_)


def tool_states(db_url, ref, service, op=None):
    sql = "SELECT state FROM app.tool_calls WHERE case_ref = %s AND service = %s"
    args = [ref, service]
    if op:
        sql += " AND op = %s"
        args.append(op)
    with connect(db_url) as conn:
        return [r["state"] for r in conn.execute(sql + " ORDER BY id", args).fetchall()]


def finished(db_url, ref, timeout=150):
    """Wait for the outcome and the reply (a confirmation is written after the outcome)."""
    return wait_for(
        lambda: one(
            db_url,
            """SELECT o.outcome, r.kind FROM app.outcomes o JOIN app.replies r USING (case_ref)
               WHERE o.case_ref = %s""",
            ref,
        ),
        timeout=timeout,
    )


def assert_exactly_once(db_url, ref, outcome, net):
    """The invariants every crash test ends with."""
    row = finished(db_url, ref)
    assert row["outcome"] == outcome
    if outcome == "booked":
        assert row["kind"] == "confirmation"
    assert net_effects(db_url, ref) == net, "the simulators' effects don't match the outcome"
    assert events(db_url, ref, "outcome.recorded") == 1
    assert events(db_url, ref, "reply.written") == 1
    assert count(db_url, "SELECT 1 FROM app.plans WHERE case_ref = %s", ref) == 1
    assert one(db_url, "SELECT status FROM app.letters WHERE case_ref = %s", ref)["status"] == (
        outcome
    )
    stuck = count(
        db_url, "SELECT 1 FROM app.tool_calls WHERE case_ref = %s AND state = 'in_flight'", ref
    )
    assert stuck == 0, "a tool call was left in flight"


def kill_and_restart(worker):
    assert worker.wait_for_death(timeout=90) == -9
    worker.start()


# --- the simulators kill the worker straight after a commit -------------------------------


@pytest.mark.parametrize("service", ["stockroom", "workshop", "sleigh"])
def test_worker_killed_after_a_service_commits_books_exactly_once(
    wf, worker, db_url, sim_urls, new_letter, service
):
    ref = new_letter(KITE)
    httpx.post(
        sim_urls[service] + "/admin/faults", json={"fault": "kill_worker_after_commit"}
    ).raise_for_status()
    wf.letter.run(letter_input(ref, KITE), wait_for_result=False)
    kill_and_restart(worker)  # the parent and the tool task die together
    assert_exactly_once(db_url, ref, "booked", (1, 1, 1))
    # The killed call is replayed under the same key: the service answers from its record.
    assert tool_states(db_url, ref, service) == ["abandoned", "replayed"]


def test_worker_killed_while_undoing_a_failed_grant(wf, worker, db_url, sim_urls, new_letter):
    ref = new_letter(KITE)
    # The Sleigh rejects the booking for good (a planted key clash: 409), so the build and
    # reservation are undone. The Workshop kills the worker as its cancel (call 2) commits.
    httpx.post(
        sim_urls["workshop"] + "/admin/reset",
        json={
            "catalog": [],
            "faults": [
                {"id": "k1", "service": "workshop", "call": 2, "fault": "kill_worker_after_commit"}
            ],
        },
    ).raise_for_status()
    with connect(db_url, autocommit=True) as conn:
        conn.execute(
            """INSERT INTO sim.idempotency (service, idem_key, request_hash, response_status,
                   response_body, call_no)
               VALUES ('sleigh', %s, 'planted', 201, '{}', 0)""",
            (f"{ref}:sleigh:book:0",),
        )
    wf.letter.run(letter_input(ref, KITE), wait_for_result=False)
    kill_and_restart(worker)
    assert_exactly_once(db_url, ref, "refused", (0, 0, 0))
    assert tool_states(db_url, ref, "workshop", "cancel") == ["abandoned", "replayed"]
    assert tool_states(db_url, ref, "stockroom", "release") == ["ok"]


# --- failpoints inside our own tasks ------------------------------------------------------


def test_worker_killed_before_the_first_effect(wf, worker, db_url, new_letter, failpoint):
    ref = new_letter(KITE)
    failpoint("letter:before_effects")
    wf.letter.run(letter_input(ref, KITE), wait_for_result=False)
    kill_and_restart(worker)
    assert_exactly_once(db_url, ref, "booked", (1, 1, 1))
    for service in ("stockroom", "workshop", "sleigh"):
        assert tool_states(db_url, ref, service) == ["ok"]  # nothing was called twice


def test_worker_killed_after_reading_keeps_the_first_plan(
    wf, worker, db_url, new_letter, failpoint
):
    ref = new_letter(KITE)
    failpoint("read_letter:after_save")
    wf.letter.run(letter_input(ref, KITE), wait_for_result=False)
    kill_and_restart(worker)
    assert_exactly_once(db_url, ref, "booked", (1, 1, 1))
    # The retried read is kept for history, but the plan was frozen by the first one.
    assert count(db_url, "SELECT 1 FROM app.readings WHERE case_ref = %s", ref) == 2
    first = one(db_url, "SELECT min(id) AS id FROM app.readings WHERE case_ref = %s", ref)["id"]
    plan = one(db_url, "SELECT reading_id FROM app.plans WHERE case_ref = %s", ref)
    assert plan["reading_id"] == first


def test_worker_killed_after_the_outcome_is_recorded(wf, worker, db_url, new_letter, failpoint):
    ref = new_letter(KITE)
    failpoint("finalize:after_outcome")
    wf.letter.run(letter_input(ref, KITE), wait_for_result=False)
    kill_and_restart(worker)
    assert_exactly_once(db_url, ref, "booked", (1, 1, 1))  # and the confirmation still went


def test_worker_killed_after_the_reply_is_saved(wf, worker, db_url, new_letter, failpoint):
    ref = new_letter(DRAGON)
    failpoint("write_reply:after_save")
    wf.letter.run(letter_input(ref, DRAGON), wait_for_result=False)
    kill_and_restart(worker)
    assert_exactly_once(db_url, ref, "refused", (0, 0, 0))
    assert one(db_url, "SELECT kind FROM app.replies WHERE case_ref = %s", ref)["kind"] == (
        "refusal"
    )


# --- waiting for an Elf -------------------------------------------------------------------


def test_approval_survives_the_worker_dying_while_it_waits(wf, worker, db_url, new_letter):
    ref = new_letter(DRUMS)
    wf.letter.run(letter_input(ref, DRUMS), wait_for_result=False)
    approval_id = wait_for_approval(db_url, ref)
    worker.stop()  # SIGKILL while the letter is parked on the Elf
    with connect(db_url) as conn:
        assert approvals.decide(conn, approval_id, "approved", "pip").won  # no worker running
    worker.start()
    assert_exactly_once(db_url, ref, "booked", (2, 2, 2))
    row = one(db_url, "SELECT status FROM app.approvals WHERE case_ref = %s", ref)
    assert row["status"] == "approved"
