"""The stuck-letter sweeper's rules, with run statuses supplied by the test."""

import uuid
from datetime import timedelta

import pytest

from letter_room.db.conn import connect
from letter_room.letters import seed_catalog, store_letter, submit_letter
from letter_room.sweeper import sweep

QUIET = timedelta(minutes=5)


@pytest.fixture
def conn(db_url):
    with connect(db_url, autocommit=True) as c:
        c.execute("TRUNCATE app.outbox, app.events, app.outcomes, app.letters CASCADE")
        seed_catalog(c, [{"sku": "SW-KITE", "name": "Kite"}])
        yield c


def letter(conn, run_id="run-1", age=timedelta(minutes=10), queued=False) -> str:
    ref = f"NP-S{uuid.uuid4().hex[:6].upper()}"
    if queued:
        submit_letter(conn, ref, "Ada", "a kite please", "manual")
    else:
        store_letter(conn, ref, "Ada", "a kite please", "manual")
    conn.execute("UPDATE app.letters SET hatchet_run_id = %s WHERE case_ref = %s", (run_id, ref))
    age_letters(conn, age, ref)
    return ref


def age_letters(conn, age, ref=None):
    """Move updated_at into the past (its trigger would set it to now)."""
    with conn.transaction():
        conn.execute("ALTER TABLE app.letters DISABLE TRIGGER USER")
        conn.execute(
            "UPDATE app.letters SET updated_at = now() - %s WHERE %s::text IS NULL OR case_ref = %s",
            (age, ref, ref),
        )
        conn.execute("ALTER TABLE app.letters ENABLE TRIGGER USER")


def statuses(mapping):
    return lambda run_id: mapping[run_id]


def queued_restarts(conn, ref):
    return conn.execute(
        "SELECT dedupe_key FROM app.outbox WHERE payload->>'case_ref' = %s AND sent_at IS NULL",
        (ref,),
    ).fetchall()


@pytest.mark.parametrize("status", ["FAILED", "CANCELLED", "COMPLETED"])
def test_a_dead_run_without_an_outcome_is_restarted(conn, status):
    ref = letter(conn)
    out = sweep(conn, statuses({"run-1": status}), QUIET)
    assert out.restarted == [ref]
    assert [r["dedupe_key"] for r in queued_restarts(conn, ref)] == [f"trigger_run:{ref}:restart:1"]
    detail = conn.execute(
        "SELECT status_detail FROM app.letters WHERE case_ref = %s", (ref,)
    ).fetchone()["status_detail"]
    assert status in detail


@pytest.mark.parametrize("status", ["QUEUED", "RUNNING"])
def test_a_live_run_is_left_alone(conn, status):
    ref = letter(conn)
    out = sweep(conn, statuses({"run-1": status}), QUIET)
    assert out.restarted == [] and out.checked == 1
    assert queued_restarts(conn, ref) == []


def test_recent_letters_and_finished_letters_are_not_checked(conn):
    letter(conn, age=timedelta(seconds=10))
    done = letter(conn)
    conn.execute("INSERT INTO app.outcomes (case_ref, outcome) VALUES (%s, 'refused')", (done,))
    out = sweep(conn, statuses({}), QUIET)
    assert out.checked == 0


def test_a_letter_still_in_the_outbox_is_the_dispatchers_job(conn):
    ref = letter(conn, run_id=None, queued=True)
    out = sweep(conn, statuses({}), QUIET)
    assert out.restarted == []
    assert len(queued_restarts(conn, ref)) == 1  # only the original trigger


def test_a_letter_with_no_run_and_nothing_queued_is_started(conn):
    ref = letter(conn, run_id=None)
    assert sweep(conn, statuses({}), QUIET).restarted == [ref]


def test_an_unreadable_run_status_is_left_for_the_next_sweep(conn):
    letter(conn)

    def broken(run_id):
        raise ConnectionError("hatchet unreachable")

    assert sweep(conn, broken, QUIET).restarted == []


def test_after_max_restarts_the_letter_is_stuck_for_an_elf(conn):
    ref = letter(conn)
    for _ in range(2):
        assert sweep(conn, statuses({"run-1": "FAILED"}), QUIET, max_restarts=2).restarted == [ref]
        conn.execute("UPDATE app.outbox SET sent_at = now()")
        age_letters(conn, timedelta(minutes=10))
    out = sweep(conn, statuses({"run-1": "FAILED"}), QUIET, max_restarts=2)
    assert out.gave_up == [ref]
    row = conn.execute(
        "SELECT status, status_detail FROM app.letters WHERE case_ref = %s", (ref,)
    ).fetchone()
    assert row["status"] == "stuck" and "Needs an Elf" in row["status_detail"]
    assert sweep(conn, statuses({"run-1": "FAILED"}), QUIET).checked == 0  # not swept again
