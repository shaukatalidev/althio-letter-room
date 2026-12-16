"""Whole letters through Hatchet: read → decide → (ask an Elf) → reserve → build → book.

Checks the outcome on record, what the simulators actually committed, and the reply.
"""

import time
import uuid

import httpx
import pytest

from letter_room import approvals
from letter_room.db.conn import connect
from letter_room.letters import seed_catalog, store_letter

pytestmark = pytest.mark.hatchet

CATALOG = [
    {"sku": "LTR-KITE", "name": "Blue kite", "stock": 10},
    {"sku": "LTR-DRUM", "name": "Toy drum", "stock": 10},
]


@pytest.fixture
def wf(worker):
    from letter_room.workflows import letter  # imported after the test namespace is set

    return letter


@pytest.fixture
def new_letter(db_url, sim_urls):
    for url in sim_urls.values():
        httpx.post(url + "/admin/reset", json={"catalog": CATALOG, "faults": []}).raise_for_status()
    with connect(db_url, autocommit=True) as conn:
        seed_catalog(conn, CATALOG)

    def make(body, child="Test"):
        ref = f"NP-L{uuid.uuid4().hex[:6].upper()}"
        with connect(db_url, autocommit=True) as conn:
            store_letter(conn, ref, child, body, "manual")
        return ref

    return make


def letter_input(ref, body, child="Test"):
    from letter_room.workflows.models import LetterInput

    return LetterInput(case_ref=ref, child_name=child, body=body, source="manual")


def net_effects(db_url, ref):
    signs = {"reserve": 1, "release": -1, "build": 1, "book": 1, "cancel": -1}
    net = {"stockroom": 0, "workshop": 0, "sleigh": 0}
    with connect(db_url) as conn:
        for row in conn.execute(
            "SELECT service, op, qty FROM sim.effects WHERE case_ref = %s", (ref,)
        ).fetchall():
            net[row["service"]] += signs[row["op"]] * row["qty"]
    return (net["stockroom"], net["workshop"], net["sleigh"])


def one(db_url, sql, *args):
    with connect(db_url) as conn:
        return conn.execute(sql, args).fetchone()


def wait_for_approval(db_url, ref, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        row = one(db_url, "SELECT id FROM app.approvals WHERE case_ref = %s", ref)
        if row:
            return str(row["id"])
        time.sleep(0.2)
    raise AssertionError(f"no approval opened for {ref}")


def test_clear_wish_is_booked_once(wf, db_url, new_letter):
    body = "Dear Santa, a blue kite please!"
    ref = new_letter(body)
    out = wf.letter.run(letter_input(ref, body))
    assert (out.outcome, out.decision, out.skus) == ("booked", "grant", ["LTR-KITE"])
    assert net_effects(db_url, ref) == (1, 1, 1)
    assert one(db_url, "SELECT outcome, sku FROM app.outcomes WHERE case_ref = %s", ref) == {
        "outcome": "booked",
        "sku": "LTR-KITE",
    }
    assert one(db_url, "SELECT status FROM app.letters WHERE case_ref = %s", ref)["status"] == (
        "booked"
    )


def test_impossible_wish_is_refused_with_no_effects(wf, db_url, new_letter):
    body = "I want a real live dragon"
    ref = new_letter(body)
    out = wf.letter.run(letter_input(ref, body))
    assert (out.outcome, out.decision) == ("refused", "refuse")
    assert net_effects(db_url, ref) == (0, 0, 0)
    reply = one(db_url, "SELECT kind, body FROM app.replies WHERE case_ref = %s", ref)
    assert reply["kind"] == "refusal" and "Dear Test" in reply["body"]


@pytest.mark.parametrize(
    ("decision", "outcome", "net"),
    [
        ("approved", "booked", (2, 2, 2)),
        ("rejected", "refused", (0, 0, 0)),
    ],
)
def test_elf_decides(wf, db_url, new_letter, decision, outcome, net):
    body = "Please may I have two toy drums, one for my brother"
    ref = new_letter(body)
    run = wf.letter.run(letter_input(ref, body), wait_for_result=False)
    approval_id = wait_for_approval(db_url, ref)
    assert net_effects(db_url, ref) == (0, 0, 0)  # nothing happens before an Elf answers
    with connect(db_url) as conn:
        assert approvals.decide(conn, approval_id, decision, "pip").won
    out = run.result()
    out = out if isinstance(out, dict) else out.model_dump()
    assert out["outcome"] == outcome
    assert out["approval"]["status"] == decision
    assert net_effects(db_url, ref) == net


def test_unanswered_approval_ends_as_a_kind_refusal(wf, db_url, new_letter):
    body = "Something cool please"
    ref = new_letter(body)
    out = wf.letter.run(letter_input(ref, body))  # ladder: 3s, 6s, 9s
    assert (out.outcome, out.approval.status) == ("refused", "expired")
    assert net_effects(db_url, ref) == (0, 0, 0)
    row = one(db_url, "SELECT status, escalation_level FROM app.approvals WHERE case_ref = %s", ref)
    assert (row["status"], row["escalation_level"]) == ("expired", 2)
    assert one(db_url, "SELECT kind FROM app.replies WHERE case_ref = %s", ref)["kind"] == (
        "need_more_time"
    )


def test_permanent_failure_after_build_is_undone(wf, db_url, new_letter):
    body = "A blue kite please"
    ref = new_letter(body)
    # Plant a stored request under the booking's key with a different payload: the Sleigh
    # answers 409 (key reused), which is final, so the build and reservation must be undone.
    with connect(db_url, autocommit=True) as conn:
        conn.execute(
            """INSERT INTO sim.idempotency (service, idem_key, request_hash, response_status,
                   response_body, call_no)
               VALUES ('sleigh', %s, 'planted', 201, '{}', 0)""",
            (f"{ref}:sleigh:book:0",),
        )
    out = wf.letter.run(letter_input(ref, body))
    assert out.outcome == "refused"
    assert net_effects(db_url, ref) == (0, 0, 0)
    with connect(db_url) as conn:
        ops = [
            (r["service"], r["op"])
            for r in conn.execute(
                "SELECT service, op FROM sim.effects WHERE case_ref = %s ORDER BY id", (ref,)
            ).fetchall()
        ]
    assert ops == [
        ("stockroom", "reserve"),
        ("workshop", "build"),
        ("workshop", "cancel"),
        ("stockroom", "release"),
    ]


@pytest.mark.crash
@pytest.mark.parametrize(("service", "net"), [("workshop", (1, 1, 1)), ("sleigh", (1, 1, 1))])
def test_worker_killed_mid_letter_books_exactly_once(
    wf, worker, db_url, sim_urls, new_letter, service, net
):
    body = "A blue kite please"
    ref = new_letter(body)
    httpx.post(
        sim_urls[service] + "/admin/faults", json={"fault": "kill_worker_after_commit"}
    ).raise_for_status()
    run = wf.letter.run(letter_input(ref, body), wait_for_result=False)
    assert worker.wait_for_death(timeout=60) == -9  # parent and tool task die together
    worker.start()
    out = run.result()
    out = out if isinstance(out, dict) else out.model_dump()
    assert out["outcome"] == "booked"
    assert net_effects(db_url, ref) == net
    with connect(db_url) as conn:
        states = [
            r["state"]
            for r in conn.execute(
                "SELECT state FROM app.tool_calls WHERE case_ref = %s AND service = %s ORDER BY id",
                (ref, service),
            ).fetchall()
        ]
    assert states == ["abandoned", "replayed"]


@pytest.mark.crash
def test_approval_survives_the_worker_dying_while_it_waits(wf, worker, db_url, new_letter):
    body = "Please may I have two toy drums, one for my brother"
    ref = new_letter(body)
    run = wf.letter.run(letter_input(ref, body), wait_for_result=False)
    approval_id = wait_for_approval(db_url, ref)
    worker.stop()  # SIGKILL while the letter is parked on the Elf
    with connect(db_url) as conn:
        assert approvals.decide(conn, approval_id, "approved", "pip").won  # no worker running
    worker.start()
    out = run.result()
    out = out if isinstance(out, dict) else out.model_dump()
    assert (out["outcome"], out["approval"]["status"]) == ("booked", "approved")
    assert net_effects(db_url, ref) == (2, 2, 2)
