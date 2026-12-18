"""The desk drives the real workflow: a letter written through the API waits for an Elf,
the Elf approves through the API, and the letter is booked exactly once."""

import pytest
from fastapi.testclient import TestClient

from letter_room.api.app import create_app

from .test_intake_and_sweeper import wait_for
from .test_letter import net_effects

pytestmark = pytest.mark.hatchet


@pytest.fixture
def desk(worker, db_url):
    with TestClient(create_app(db_url)) as client:
        yield client


def test_an_elf_approves_from_the_desk_and_the_letter_is_booked(desk, db_url, new_letter):
    new_letter("unused")  # resets the simulators and seeds the catalog
    resp = desk.post(
        "/api/letters",
        json={"child_name": "Ben", "body": "Please may I have two toy drums, one for my brother"},
    )
    ref = resp.json()["case_ref"]

    def waiting():
        rows = desk.get("/api/letters", params={"view": "needs-you", "q": ref}).json()["letters"]
        return rows and rows[0]["approval_id"]

    approval_id = wait_for(waiting, timeout=60)
    question = desk.get(f"/api/approvals/{approval_id}").json()
    assert question["case_ref"] == ref and question["proposed_action"]["kind"] == "grant"

    ok = desk.post(f"/api/approvals/{approval_id}/decision", json={"decision": "approved"})
    late = desk.post(f"/api/approvals/{approval_id}/decision", json={"decision": "rejected"})
    assert ok.status_code == 200 and late.status_code == 409

    def booked():
        page = desk.get(f"/api/letters/{ref}").json()
        return page if page["outcome"] and page["reply"] else None

    page = wait_for(booked, timeout=90)
    assert page["outcome"]["outcome"] == "booked"
    assert page["reply"]["kind"] == "confirmation"
    assert page["status_line"] == "Booked: on the sleigh"
    assert [s["step"] for s in page["steps"]] == [
        "read",
        "decide",
        "approval",
        "reserve",
        "build",
        "book",
        "finalize",
    ]
    assert net_effects(db_url, ref) == (2, 2, 2)
