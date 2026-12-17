"""Letters in through the outbox, and the sweeper restarting a letter whose run was killed."""

import time
from datetime import timedelta

import httpx
import pytest

from letter_room.db.conn import connect
from letter_room.letters import submit_letter
from letter_room.sweeper import sweep

from .test_letter import net_effects, one

pytestmark = pytest.mark.hatchet


def wait_for(fn, timeout=90, every=0.3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = fn()
        if value:
            return value
        time.sleep(every)
    raise AssertionError(f"timed out waiting for {fn}")


def outcome(db_url, ref):
    row = one(db_url, "SELECT outcome FROM app.outcomes WHERE case_ref = %s", ref)
    return row and row["outcome"]


def test_a_submitted_letter_is_started_by_the_outbox(worker, db_url, new_letter):
    ref = new_letter("unused")  # resets the sims and seeds the catalog
    ref = ref.replace("NP-L", "NP-I")
    with connect(db_url, autocommit=True) as conn:
        assert submit_letter(conn, ref, "Ada", "A blue kite please", "manual")
    assert wait_for(lambda: outcome(db_url, ref)) == "booked"
    assert net_effects(db_url, ref) == (1, 1, 1)
    row = one(db_url, "SELECT hatchet_run_id FROM app.letters WHERE case_ref = %s", ref)
    sent = one(db_url, "SELECT sent_at FROM app.outbox WHERE dedupe_key = %s", f"trigger_run:{ref}")
    assert row["hatchet_run_id"] and sent["sent_at"]


@pytest.mark.crash
def test_the_sweeper_restarts_a_cancelled_letter_and_it_books_once(
    worker, db_url, sim_urls, new_letter
):
    from letter_room.workflows.client import hatchet

    ref = new_letter("unused").replace("NP-L", "NP-W")
    # The Workshop hangs on the first build, so the letter is mid-grant when we cancel it.
    httpx.post(sim_urls["workshop"] + "/admin/faults", json={"fault": "timeout"}).raise_for_status()
    with connect(db_url, autocommit=True) as conn:
        submit_letter(conn, ref, "Ada", "A blue kite please", "manual")
    run_id = wait_for(
        lambda: one(
            db_url,
            """SELECT l.hatchet_run_id FROM app.letters l JOIN app.tool_calls t USING (case_ref)
               WHERE l.case_ref = %s AND t.service = 'workshop'""",
            ref,
        )
    )["hatchet_run_id"]
    hatchet.runs.cancel(run_id)
    wait_for(lambda: hatchet.runs.get_status(run_id) == "CANCELLED", timeout=30)
    assert outcome(db_url, ref) is None

    with connect(db_url, autocommit=True) as conn:
        result = sweep(conn, hatchet.runs.get_status, quiet_for=timedelta(0))
    assert ref in result.restarted

    assert wait_for(lambda: outcome(db_url, ref)) == "booked"
    assert net_effects(db_url, ref) == (1, 1, 1)
    new_run = one(db_url, "SELECT hatchet_run_id FROM app.letters WHERE case_ref = %s", ref)
    assert new_run["hatchet_run_id"] != run_id
