"""The Elf's desk API against a real database: inbox grouping, the letter page, deciding
an approval (first Elf wins), writing a letter, and live updates over SSE."""

import json
import threading
import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from letter_room.api.app import create_app
from letter_room.db.conn import connect
from letter_room.letters import seed_catalog, store_letter
from letter_room.workflows import letter_db as db
from letter_room.workflows import recording
from letter_room.workflows.models import OpenApprovalInput

from .test_letter_db import freeze, run

CATALOG = [{"sku": "DB-KITE", "name": "Kite"}, {"sku": "DB-BIKE", "name": "Bike"}]
H = timedelta(hours=1)


@pytest.fixture(scope="module")
def client(db_url):
    with TestClient(create_app(db_url)) as c:
        yield c


def new_ref(prefix="NP-A"):
    return f"{prefix}{uuid.uuid4().hex[:6].upper()}"


@pytest.fixture
def letters(db_url):
    """Three letters: one being made (the Workshop timed out once), one waiting for an
    Elf, one booked."""
    granting, waiting, booked = new_ref(), new_ref(), new_ref()
    with connect(db_url, autocommit=True) as conn:
        seed_catalog(conn, CATALOG)
        store_letter(conn, granting, "Ada", "A kite please", "manual")
        store_letter(conn, waiting, "Ben", "Something nice", "manual")
        store_letter(conn, booked, "Cy", "A bike please", "manual")
    freeze(db_url, granting, "DB-KITE")
    run(db_url, lambda c: db.advance_status(c, granting, "granting", "Making the toy"))

    async def workshop_timed_out(c):
        call = await recording.start_attempt(
            c,
            case_ref=granting,
            step="build",
            line_no=0,
            service="workshop",
            op="build",
            idem_key=f"{granting}:workshop:build:0",
            attempt=3,
            task_run_id=None,
        )
        await recording.finish_attempt(
            c, call, state="timeout", step_state="retrying", error_message="timed out"
        )

    run(db_url, workshop_timed_out)
    # read_letter writes these steps; written after the build here to check the order.
    run(db_url, lambda c: db.set_step(c, granting, "decide", "done"))
    run(db_url, lambda c: db.set_step(c, granting, "read", "done"))
    inp = OpenApprovalInput(
        case_ref=waiting,
        reason_code="vague",
        question="Please read Ben's letter. Nothing will be built.",
        proposed_action={"kind": "reply_only"},
        context={"child_name": "Ben"},
    )
    handle = run(db_url, lambda c: db.open_approval(c, inp, H, 2 * H, 3 * H))
    run(db_url, lambda c: db.advance_status(c, waiting, "awaiting_elf", "Waiting"))
    freeze(db_url, booked, "DB-BIKE")
    run(db_url, lambda c: db.record_outcome(c, booked, "booked", "DB-BIKE", "On the sleigh"))
    return {
        "granting": granting,
        "waiting": waiting,
        "booked": booked,
        "approval_id": handle.approval_id,
    }


def refs(resp):
    return [row["case_ref"] for row in resp.json()["letters"]]


def test_the_inbox_groups_letters_by_what_they_need(client, letters):
    needs_you = client.get("/api/letters", params={"view": "needs-you"})
    in_flight = client.get("/api/letters", params={"view": "in-flight"})
    done = client.get("/api/letters", params={"view": "done"})
    assert letters["waiting"] in refs(needs_you)
    assert letters["granting"] in refs(in_flight)
    assert letters["booked"] in refs(done)
    assert letters["booked"] not in refs(needs_you) + refs(in_flight)
    counts = done.json()["counts"]
    assert counts["all"] == counts["needs-you"] + counts["in-flight"] + counts["done"]


def test_an_inbox_row_speaks_to_an_elf(client, letters):
    rows = client.get("/api/letters", params={"view": "in-flight"}).json()["letters"]
    row = next(r for r in rows if r["case_ref"] == letters["granting"])
    assert row["wish"] == "Kite"
    assert row["status_line"] == "The Workshop didn't answer in time, trying again (try 3 of 13)"
    waiting = client.get("/api/letters", params={"view": "needs-you"}).json()["letters"]
    row = next(r for r in waiting if r["case_ref"] == letters["waiting"])
    assert row["status_line"] == "Waiting for an Elf" and row["approval_id"]


def test_search_finds_a_letter_by_child_or_words(client, letters):
    found = client.get("/api/letters", params={"view": "all", "q": "bike please"})
    assert letters["booked"] in refs(found)
    assert letters["granting"] not in refs(found)
    by_ref = client.get("/api/letters", params={"view": "all", "q": letters["waiting"]})
    assert refs(by_ref) == [letters["waiting"]]


def test_the_letter_page_has_everything_in_order(client, letters):
    page = client.get(f"/api/letters/{letters['granting']}").json()
    assert page["plan"]["decision"] == "grant"
    assert page["plan"]["items"][0]["name"] == "Kite"
    assert page["readings"][0]["frozen"] is True
    assert [s["step"] for s in page["steps"]][:3] == ["read", "decide", "build"]
    build = next(s for s in page["steps"] if s["step"] == "build")
    assert build["state"] == "retrying"
    assert build["calls"][0]["state_text"] == "No answer in time"
    call = client.get(f"/api/letters/{letters['granting']}/calls/{build['calls'][0]['id']}")
    assert call.json()["attempts"][0]["state"] == "timeout"
    assert client.get("/api/letters/NP-NOPE").status_code == 404


def test_first_elf_wins_and_the_second_is_told_who(client, letters, db_url):
    url = f"/api/approvals/{letters['approval_id']}/decision"
    assert letters["approval_id"] in [
        a["id"] for a in client.get("/api/approvals").json()["approvals"]
    ]
    first = client.post(url, json={"decision": "rejected", "note": "Write back and ask"})
    second = client.post(url, json={"decision": "approved"})
    assert first.status_code == 200 and first.json()["status"] == "rejected"
    assert second.status_code == 409
    detail = second.json()["detail"]
    assert detail["message"] == "Already rejected by elf" and detail["decided_at"]
    with connect(db_url) as conn:
        sent = conn.execute(
            "SELECT count(*) AS n FROM app.outbox WHERE dedupe_key = %s",
            (f"push_event:elf:decision:{letters['approval_id']}",),
        ).fetchone()["n"]
    assert sent == 1  # only the winner tells the workflow
    assert (
        client.post(
            f"/api/approvals/{uuid.uuid4()}/decision", json={"decision": "approved"}
        ).status_code
        == 404
    )


def test_writing_a_letter_queues_its_run(client, db_url):
    resp = client.post("/api/letters", json={"child_name": "Dot", "body": "A drum please"})
    assert resp.status_code == 201
    ref = resp.json()["case_ref"]
    with connect(db_url) as conn:
        row = conn.execute(
            "SELECT sent_at FROM app.outbox WHERE dedupe_key = %s", (f"trigger_run:{ref}",)
        ).fetchone()
    assert row is not None
    assert client.post("/api/letters", json={"child_name": "", "body": "x"}).status_code == 422


def read_sse(client, path, headers, want: int, timeout=10) -> list[dict]:
    """Collect `want` data messages from the stream, then hang up."""
    got: list[dict] = []
    done = threading.Event()

    def reader():
        with client.stream("GET", path, headers=headers) as resp:
            for line in resp.iter_lines():
                if line.startswith("data: "):
                    got.append(json.loads(line[6:]))
                    if len(got) >= want:
                        break
        done.set()

    threading.Thread(target=reader, daemon=True).start()
    done.wait(timeout)
    return got


def test_a_reconnecting_desk_gets_what_it_missed(client, db_url):
    with connect(db_url, autocommit=True) as conn:
        last = conn.execute("SELECT max(id) AS id FROM app.events").fetchone()["id"]
        ref = new_ref()
        store_letter(conn, ref, "Eve", "A kite", "manual")  # one event: letter.received
    got = read_sse(client, "/api/stream", {"Last-Event-ID": str(last)}, want=1)
    assert got and got[0]["case_ref"] == ref and got[0]["type"] == "letter.received"


def test_new_events_arrive_live(client, db_url):
    ref = new_ref()
    got: list[dict] = []

    def write_soon():
        import time

        time.sleep(1)
        with connect(db_url, autocommit=True) as conn:
            store_letter(conn, ref, "Fin", "A bike", "manual")

    threading.Thread(target=write_soon, daemon=True).start()
    got = read_sse(client, "/api/stream", {}, want=2)  # hello, then the new letter
    assert got[0]["type"] == "hello"
    assert got[1]["case_ref"] == ref
