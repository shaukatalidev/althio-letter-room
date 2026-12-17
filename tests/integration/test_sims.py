"""Simulator behaviour against docs/sims.md, on a real (throwaway) Postgres."""

import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from letter_room.db.conn import connect
from letter_room.sims.app import create_app
from letter_room.sims.config import SimConfig
from letter_room.sims.export import export_logs

CATALOG = [{"sku": "KITE", "name": "Kite", "stock": 2}, {"sku": "BIKE", "name": "Bike", "stock": 5}]


@pytest.fixture
def sims(db_url):
    clients = {}
    for service in ("stockroom", "workshop", "sleigh"):
        config = SimConfig(
            service=service, database_url=db_url, hang_s=0.3, slow_s=0.2, bookings_per_minute=3
        )
        client = TestClient(create_app(config))
        client.__enter__()
        client.post("/admin/reset", json={"catalog": CATALOG, "faults": []}).raise_for_status()
        clients[service] = client
    yield clients
    for client in clients.values():
        client.__exit__(None, None, None)


def reserve(sims, key="NP-0001:stockroom:reserve:0", sku="KITE", case_ref="NP-0001", qty=1):
    return sims["stockroom"].post(
        "/reserve",
        json={"case_ref": case_ref, "sku": sku, "qty": qty},
        headers={"Idempotency-Key": key},
    )


def effects(db_url, service):
    with connect(db_url) as conn:
        return conn.execute(
            "SELECT op, case_ref, sku, qty FROM sim.effects WHERE service = %s ORDER BY id",
            (service,),
        ).fetchall()


def arm(sims, service, fault, **params):
    sims[service].post("/admin/faults", json={"fault": fault, "params": params}).raise_for_status()


def schedule(sims, service, faults):
    sims[service].post(
        "/admin/reset", json={"catalog": CATALOG, "faults": faults}
    ).raise_for_status()


# --- happy path and idempotency ---------------------------------------------------


def test_reserve_commits_once_and_replays(sims, db_url):
    first = reserve(sims)
    assert first.status_code == 201
    assert first.json()["result"]["status"] == "reserved"
    assert first.json()["replayed"] is False

    again = reserve(sims)
    assert again.status_code == 201
    assert again.json()["replayed"] is True
    assert again.json()["result"] == first.json()["result"]
    assert again.json()["call_no"] == first.json()["call_no"] + 1  # replays are counted calls

    assert effects(db_url, "stockroom") == [
        {"op": "reserve", "case_ref": "NP-0001", "sku": "KITE", "qty": 1}
    ]


def test_same_key_different_body_is_a_conflict(sims, db_url):
    reserve(sims)
    r = reserve(sims, sku="BIKE")
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "idempotency_conflict"
    assert len(effects(db_url, "stockroom")) == 1


def test_concurrent_requests_with_one_key_commit_once(sims, db_url):
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(lambda _: reserve(sims, sku="BIKE"), range(8)))
    assert {r.status_code for r in results} == {201}
    assert len({r.json()["result"]["reservation_id"] for r in results}) == 1
    assert sum(not r.json()["replayed"] for r in results) == 1
    assert len(effects(db_url, "stockroom")) == 1


def test_missing_key_and_bad_body_are_rejected_but_counted(sims):
    no_key = sims["stockroom"].post("/reserve", json={"case_ref": "NP-0001", "sku": "KITE"})
    assert no_key.status_code == 400
    assert no_key.json()["error"]["code"] == "missing_idempotency_key"
    bad = sims["stockroom"].post("/reserve", json={"sku": "KITE"}, headers={"Idempotency-Key": "k"})
    assert bad.status_code == 422
    assert bad.json()["call_no"] == 2
    assert sims["stockroom"].get("/healthz").status_code == 200  # not counted
    assert reserve(sims).json()["call_no"] == 3


def test_out_of_stock_is_stored_for_the_key(sims, db_url):
    assert reserve(sims, key="a", qty=2).status_code == 201
    r = reserve(sims, key="b", case_ref="NP-0002", qty=1)
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "out_of_stock"
    assert reserve(sims, key="b", case_ref="NP-0002", qty=1).status_code == 409
    assert len(effects(db_url, "stockroom")) == 1


def test_unknown_sku(sims):
    r = reserve(sims, sku="DRAGON")
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "unknown_sku"


def test_release_returns_stock_once(sims, db_url):
    rid = reserve(sims, qty=2).json()["result"]["reservation_id"]
    body = {"case_ref": "NP-0001", "reservation_id": rid}
    rel = sims["stockroom"].post("/release", json=body, headers={"Idempotency-Key": "rel-1"})
    assert rel.status_code == 200
    # A second release with a new key succeeds without a second effect.
    again = sims["stockroom"].post("/release", json=body, headers={"Idempotency-Key": "rel-2"})
    assert again.status_code == 200
    assert [e["op"] for e in effects(db_url, "stockroom")] == ["reserve", "release"]
    stock = sims["stockroom"].get("/stock").json()["result"]["items"]
    assert {i["sku"]: i["available"] for i in stock}["KITE"] == 2


def test_release_checks_the_letter(sims):
    rid = reserve(sims).json()["result"]["reservation_id"]
    r = sims["stockroom"].post(
        "/release",
        json={"case_ref": "NP-9999", "reservation_id": rid},
        headers={"Idempotency-Key": "x"},
    )
    assert r.status_code == 404


def test_build_book_and_cancel(sims, db_url):
    build = sims["workshop"].post(
        "/build",
        json={"case_ref": "NP-0001", "sku": "KITE", "reservation_ref": "res_1"},
        headers={"Idempotency-Key": "NP-0001:workshop:build:0"},
    )
    assert build.status_code == 201
    book = sims["sleigh"].post(
        "/book",
        json={
            "case_ref": "NP-0001",
            "sku": "KITE",
            "build_ref": build.json()["result"]["build_id"],
        },
        headers={"Idempotency-Key": "NP-0001:sleigh:book:0"},
    )
    assert book.status_code == 201
    cancel = sims["sleigh"].post(
        "/cancel",
        json={"case_ref": "NP-0001", "booking_id": book.json()["result"]["booking_id"]},
        headers={"Idempotency-Key": "NP-0001:sleigh:cancel:0"},
    )
    assert cancel.json()["result"]["status"] == "cancelled"
    assert [e["op"] for e in effects(db_url, "sleigh")] == ["book", "cancel"]
    assert [e["op"] for e in effects(db_url, "workshop")] == ["build"]


# --- faults -----------------------------------------------------------------------


def test_scheduled_fault_fires_on_its_call_number(sims, db_url):
    schedule(sims, "stockroom", [{"id": "f1", "service": "stockroom", "call": 2, "fault": "error"}])
    assert reserve(sims, key="a").status_code == 201  # call 1
    r = reserve(sims, key="b", case_ref="NP-0002")  # call 2
    assert r.status_code == 500
    assert r.json()["error"]["retryable"] is True
    assert reserve(sims, key="b", case_ref="NP-0002").status_code == 201  # call 3: retry works
    assert len(effects(db_url, "stockroom")) == 2
    fired = sims["stockroom"].get("/admin/faults").json()["faults"][0]
    assert (fired["id"], fired["fired_call_no"], fired["fired_case_ref"]) == ("f1", 2, "NP-0002")


@pytest.mark.parametrize(
    ("fault", "status", "committed"),
    [
        ("error", 500, False),
        ("rate_limit", 429, False),
        ("timeout", 504, False),
        ("slow", 201, True),
        ("lose_response_after_commit", 504, True),
        ("kill_worker_after_commit", 201, True),
    ],
)
def test_each_fault(sims, db_url, fault, status, committed):
    arm(sims, "stockroom", fault)
    r = reserve(sims)
    assert r.status_code == status
    assert (len(effects(db_url, "stockroom")) == 1) is committed
    if fault == "rate_limit":
        assert r.headers["Retry-After"] == "1"
    if fault == "kill_worker_after_commit":
        assert r.headers["X-Sim-Fault"] == "kill_worker"
    # The retry with the same key always settles to exactly one effect.
    retry = reserve(sims)
    assert retry.status_code == 201
    assert retry.json()["replayed"] is committed
    assert len(effects(db_url, "stockroom")) == 1


def test_lost_response_then_replay_returns_the_original(sims, db_url):
    arm(sims, "sleigh", "lose_response_after_commit")
    body = {"case_ref": "NP-0001", "sku": "KITE"}
    lost = sims["sleigh"].post("/book", json=body, headers={"Idempotency-Key": "k"})
    assert lost.status_code == 504
    replay = sims["sleigh"].post("/book", json=body, headers={"Idempotency-Key": "k"})
    assert replay.json()["replayed"] is True
    with connect(db_url) as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM sim.bookings").fetchall()]
    assert ids == [int(replay.json()["result"]["booking_id"].removeprefix("bkg_"))]


def test_fault_on_a_replay_still_fires(sims, db_url):
    reserve(sims)
    arm(sims, "stockroom", "kill_worker_after_commit")
    r = reserve(sims)
    assert r.headers.get("X-Sim-Fault") == "kill_worker"
    assert r.json()["replayed"] is True
    assert len(effects(db_url, "stockroom")) == 1


# --- the Sleigh's own limit ----------------------------------------------------------


def test_sleigh_limits_new_bookings_per_minute(sims, db_url):
    def book(i, key=None):
        return sims["sleigh"].post(
            "/book",
            json={"case_ref": f"NP-{i:04d}", "sku": "KITE"},
            headers={"Idempotency-Key": key or f"NP-{i:04d}:sleigh:book:0"},
        )

    assert [book(i).status_code for i in range(3)] == [201, 201, 201]
    limited = book(3)
    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "rate_limited"
    assert 1 <= int(limited.headers["Retry-After"]) <= 61
    assert book(0).json()["replayed"] is True  # replays aren't limited
    assert len(effects(db_url, "sleigh")) == 3


# --- export -----------------------------------------------------------------------


def test_export_matches_digest_format(sims, db_url, tmp_path):
    schedule(
        sims,
        "stockroom",
        [{"id": "f9", "service": "stockroom", "call": 1, "fault": "lose_response_after_commit"}],
    )
    reserve(sims)
    reserve(sims)
    with connect(db_url) as conn:
        counts = export_logs(conn, tmp_path)
    outcomes = counts.pop("outcomes")  # app.outcomes is shared with other tests here
    assert counts == {"stockroom": 1, "workshop": 0, "sleigh": 0, "faults": 1}
    rows = [json.loads(x) for x in (tmp_path / "outcomes.jsonl").read_text().splitlines()]
    assert len(rows) == outcomes and all(set(r) == {"case_ref", "outcome"} for r in rows)
    lines = (tmp_path / "stockroom.jsonl").read_text().splitlines()
    assert [json.loads(line) for line in lines] == [
        {"op": "reserve", "case_ref": "NP-0001", "sku": "KITE", "qty": 1}
    ]
    assert (tmp_path / "faults.jsonl").read_text() == '{"id": "f9"}\n'
