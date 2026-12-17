"""The Hatchet engine goes down while a letter waits for an Elf. Opt-in, because it restarts
the shared hatchet-lite container (and so interrupts a dev stack using it):

    pytest -m engine
"""

import subprocess
import time

import httpx
import pytest

from letter_room import approvals
from letter_room.db.conn import connect

from .conftest import ROOT
from .test_crash import assert_exactly_once
from .test_intake_and_sweeper import wait_for
from .test_letter import letter_input, one, wait_for_approval

pytestmark = [pytest.mark.hatchet, pytest.mark.engine]

DRUMS = "Please may I have two toy drums, one for my brother"


@pytest.fixture
def wf(worker):
    from letter_room.workflows import letter

    return letter


def compose(*args):
    subprocess.run(["docker", "compose", *args], cwd=ROOT, check=True, capture_output=True)


def wait_for_engine(timeout=120):
    def ready():
        try:
            return httpx.get("http://localhost:8888/api/ready", timeout=2).status_code == 200
        except httpx.HTTPError:
            return False

    wait_for(ready, timeout=timeout, every=1)


def test_approval_survives_the_worker_and_the_engine_restarting(
    wf, worker, dispatcher, db_url, new_letter
):
    """The whole of HLD §10's approval case: the worker dies while the letter waits, the
    Hatchet engine goes down too, and the Elf decides while both are down. The decision
    waits in the outbox until the engine is back."""
    ref = new_letter(DRUMS)
    wf.letter.run(letter_input(ref, DRUMS), wait_for_result=False)
    approval_id = wait_for_approval(db_url, ref)
    worker.stop()
    compose("stop", "hatchet-lite")
    try:
        with connect(db_url) as conn:
            assert approvals.decide(conn, approval_id, "approved", "pip").won
        # The dispatcher can't reach the engine: the event stays in the outbox.
        wait_for(
            lambda: one(
                db_url,
                """SELECT 1 AS failed FROM app.outbox WHERE kind = 'push_event'
                   AND payload->>'scope' = %s AND sent_at IS NULL AND attempts > 0""",
                ref,
            ),
            timeout=30,
        )
    finally:
        compose("start", "hatchet-lite")
        wait_for_engine()
    time.sleep(2)  # let the gRPC side settle after /api/ready
    worker.start()
    assert_exactly_once(db_url, ref, "booked", (2, 2, 2))
    sent = one(
        db_url,
        """SELECT sent_at FROM app.outbox WHERE kind = 'push_event' AND payload->>'scope' = %s""",
        ref,
    )
    assert sent["sent_at"] is not None
