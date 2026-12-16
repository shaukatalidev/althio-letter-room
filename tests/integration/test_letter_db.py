"""The letter workflow's writes: each must be safe to run twice (retries and replays)."""

import asyncio
from datetime import timedelta

import pytest
from psycopg import AsyncConnection
from psycopg.rows import dict_row

from letter_room import approvals
from letter_room.agent.policy import decide
from letter_room.agent.schema import Reading, WishItem
from letter_room.db.conn import connect
from letter_room.letters import seed_catalog, store_letter
from letter_room.workflows import letter_db as db
from letter_room.workflows.models import OpenApprovalInput

CATALOG = [{"sku": "DB-KITE", "name": "Kite"}, {"sku": "DB-BIKE", "name": "Bike"}]
H = timedelta(hours=1)


@pytest.fixture
def case_ref(db_url, request):
    ref = f"NP-D{abs(hash(request.node.name)) % 100000:05d}"
    with connect(db_url, autocommit=True) as conn:
        seed_catalog(conn, CATALOG)
        for table in ("events", "outcomes", "replies", "approvals", "steps"):
            conn.execute(f"DELETE FROM app.{table} WHERE case_ref = %s", (ref,))
        store_letter(conn, ref, "Test", "a kite please", "manual")
    return ref


def run(db_url, fn):
    async def go():
        async with await AsyncConnection.connect(
            db_url, row_factory=dict_row, autocommit=True
        ) as conn:
            return await fn(conn)

    return asyncio.run(go())


def reading(sku):
    return Reading(
        items=[WishItem(sku=sku, asked_for=sku)],
        category="clear",
        grantable=True,
        confidence=0.9,
        reasoning_summary="x",
    )


def freeze(db_url, ref, sku):
    r = reading(sku)
    plan = decide(r, {"DB-KITE", "DB-BIKE"})
    return run(
        db_url,
        lambda c: db.save_reading_and_freeze(
            c, ref, r, plan, model="m", llm_mode="fake", prompt_version="v", input_hash="h"
        ),
    )


def test_plan_is_frozen_by_the_first_reading(db_url, case_ref):
    _, first = freeze(db_url, case_ref, "DB-KITE")
    _, second = freeze(db_url, case_ref, "DB-BIKE")  # a re-run reads it differently
    assert [line.sku for line in first.lines] == ["DB-KITE"]
    assert second == first  # the plan didn't move
    with connect(db_url) as conn:
        n = conn.execute(
            "SELECT count(*) AS n FROM app.readings WHERE case_ref = %s", (case_ref,)
        ).fetchone()["n"]
    assert n == 2  # but both readings are kept for the desk


def test_status_only_moves_forward(db_url, case_ref):
    assert run(db_url, lambda c: db.advance_status(c, case_ref, "granting", "x"))
    assert not run(db_url, lambda c: db.advance_status(c, case_ref, "reading", "replayed"))
    with connect(db_url) as conn:
        row = conn.execute(
            "SELECT status FROM app.letters WHERE case_ref = %s", (case_ref,)
        ).fetchone()
    assert row["status"] == "granting"


def open_(db_url, ref, remind=H, escalate=2 * H, deadline=3 * H):
    inp = OpenApprovalInput(
        case_ref=ref, reason_code="r", question="q?", proposed_action={}, context={}
    )
    return run(db_url, lambda c: db.open_approval(c, inp, remind, escalate, deadline))


class FakeHatchet:
    def __init__(self):
        self.pushed = []

        class Events:
            def push(_, key, payload, scope=None):
                self.pushed.append((key, payload, scope))

        self.events = Events()


def test_open_approval_twice_returns_the_same_one(db_url, case_ref):
    a, b = open_(db_url, case_ref), open_(db_url, case_ref)
    assert a == b


def test_open_approval_after_an_elf_answered_does_not_ask_again(db_url, case_ref):
    a = open_(db_url, case_ref)
    with connect(db_url) as conn:
        approvals.decide(conn, a.approval_id, "approved", "pip", hatchet=FakeHatchet())
    assert open_(db_url, case_ref).approval_id == a.approval_id


def test_first_elf_wins_and_only_the_winner_wakes_the_letter(db_url, case_ref):
    a = open_(db_url, case_ref)
    h = FakeHatchet()
    with connect(db_url) as conn:
        first = approvals.decide(conn, a.approval_id, "approved", "pip", hatchet=h)
        second = approvals.decide(conn, a.approval_id, "rejected", "tinsel", hatchet=h)
    assert first.won and not second.won
    assert (second.status, second.decided_by) == ("approved", "pip")
    assert len(h.pushed) == 1
    key, payload, scope = h.pushed[0]
    assert (key, payload["decision"], scope) == ("elf:decision", "approved", case_ref)


def test_reminder_and_escalation_keep_it_open(db_url, case_ref):
    a = open_(db_url, case_ref)
    for rung, level in (("remind", 1), ("escalate", 2)):
        out = run(db_url, lambda c, rung=rung: db.close_approval(c, a.approval_id, rung))
        assert out.status == "open"
        with connect(db_url) as conn:
            row = conn.execute(
                "SELECT escalation_level FROM app.approvals WHERE id = %s", (a.approval_id,)
            ).fetchone()
        assert row["escalation_level"] == level


def test_expiry_loses_to_an_elf_who_answered_first(db_url, case_ref):
    a = open_(db_url, case_ref)
    with connect(db_url) as conn:
        approvals.decide(conn, a.approval_id, "approved", "pip", hatchet=FakeHatchet())
    out = run(db_url, lambda c: db.close_approval(c, a.approval_id, "expire"))
    assert (out.status, out.decided_by) == ("approved", "pip")


def test_expiry_closes_an_unanswered_approval(db_url, case_ref):
    a = open_(db_url, case_ref)
    assert run(db_url, lambda c: db.close_approval(c, a.approval_id, "expire")).status == "expired"
    with connect(db_url) as conn:
        late = approvals.decide(conn, a.approval_id, "approved", "pip", hatchet=FakeHatchet())
    assert (late.won, late.status) == (False, "expired")


def test_outcome_and_reply_are_written_once(db_url, case_ref):
    assert run(db_url, lambda c: db.save_reply(c, case_ref, "refusal", "first", "v")) == (
        "refusal",
        "first",
    )
    assert run(db_url, lambda c: db.save_reply(c, case_ref, "refusal", "second", "v"))[1] == "first"
    assert run(db_url, lambda c: db.record_outcome(c, case_ref, "refused", None, "d")) == "refused"
    assert (
        run(db_url, lambda c: db.record_outcome(c, case_ref, "booked", "DB-KITE", "d")) == "refused"
    )
    with connect(db_url) as conn:
        row = conn.execute(
            "SELECT status FROM app.letters WHERE case_ref = %s", (case_ref,)
        ).fetchone()
    assert row["status"] == "refused"
