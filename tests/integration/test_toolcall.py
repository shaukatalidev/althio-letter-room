"""run_tool_call: error mapping and what gets recorded for the desk (no Hatchet, real DB)."""

import asyncio

import pytest
from hatchet_sdk import NonRetryableError, RetryAfterError
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from letter_room.clients.sims import (
    SimRateLimited,
    SimRejected,
    SimTimeout,
    SimUnavailable,
    ToolResult,
)
from letter_room.db.conn import connect
from letter_room.workflows.models import EffectInput, UndoInput
from letter_room.workflows.toolcall import (
    BUILD,
    RELEASE,
    RESERVE,
    Attempt,
    Deps,
    payload_for,
    run_tool_call,
)


class ScriptedSims:
    """Plays back one response (or exception) per call and remembers what was sent."""

    def __init__(self, *script):
        self.script = list(script)
        self.sent = []

    async def call(self, service, op, payload, key):
        self.sent.append((service, op, payload, key))
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


def ok(ref_field, ref, replayed=False, call_no=1):
    return ToolResult({ref_field: ref}, call_no, replayed, 12, 201)


@pytest.fixture
def case_ref(db_url, request):
    ref = f"NP-T{abs(hash(request.node.name)) % 100000:05d}"
    with connect(db_url) as conn:
        conn.execute(
            """INSERT INTO app.letters (case_ref, child_name, body) VALUES (%s, 'Test', 'a kite')
               ON CONFLICT DO NOTHING""",
            (ref,),
        )
        conn.commit()
    return ref


def run(db_url, sims, spec, input, attempt):
    async def go():
        pool = AsyncConnectionPool(
            db_url, kwargs={"row_factory": dict_row, "autocommit": True}, open=False
        )
        await pool.open()
        try:
            return await run_tool_call(Deps(pool, sims), spec, input, attempt)
        finally:
            await pool.close()

    return asyncio.run(go())


def calls(db_url, case_ref):
    with connect(db_url) as conn:
        return conn.execute(
            "SELECT attempt, state, error_code FROM app.tool_calls WHERE case_ref = %s ORDER BY id",
            (case_ref,),
        ).fetchall()


def step(db_url, case_ref, name):
    with connect(db_url) as conn:
        return conn.execute(
            "SELECT state, attempts, external_ref FROM app.steps WHERE case_ref = %s AND step = %s",
            (case_ref, name),
        ).fetchone()


def test_success_records_ok_and_done(db_url, case_ref):
    sims = ScriptedSims(ok("reservation_id", "res_1"))
    out = run(db_url, sims, RESERVE, EffectInput(case_ref=case_ref, sku="KITE"), Attempt(1, 13))
    assert (out.external_ref, out.replayed, out.attempt) == ("res_1", False, 1)
    assert sims.sent[0][3] == f"{case_ref}:stockroom:reserve:0"
    assert calls(db_url, case_ref) == [{"attempt": 1, "state": "ok", "error_code": None}]
    assert step(db_url, case_ref, "reserve") == {
        "state": "done",
        "attempts": 1,
        "external_ref": "res_1",
    }


@pytest.mark.parametrize(
    ("error", "raised", "state"),
    [
        (SimTimeout("no answer"), SimTimeout, "timeout"),
        (SimUnavailable("boom", status=500, code="internal_error"), SimUnavailable, "error"),
        (SimRateLimited("busy", retry_after=7, status=429), RetryAfterError, "rate_limited"),
        (SimRejected("none left", status=409, code="out_of_stock"), NonRetryableError, "rejected"),
    ],
)
def test_failures_map_to_hatchet_behaviour(db_url, case_ref, error, raised, state):
    sims = ScriptedSims(error)
    with pytest.raises(raised) as e:
        run(db_url, sims, RESERVE, EffectInput(case_ref=case_ref, sku="KITE"), Attempt(1, 13))
    if raised is RetryAfterError:
        assert e.value.after.total_seconds() == 7
    assert calls(db_url, case_ref)[0]["state"] == state
    expected_step = "failed" if state == "rejected" else "retrying"
    assert step(db_url, case_ref, "reserve")["state"] == expected_step


def test_last_attempt_failure_fails_the_step(db_url, case_ref):
    sims = ScriptedSims(SimTimeout("no answer"))
    with pytest.raises(SimTimeout):
        run(db_url, sims, RESERVE, EffectInput(case_ref=case_ref, sku="KITE"), Attempt(13, 13))
    assert step(db_url, case_ref, "reserve")["state"] == "failed"


def test_timeout_then_replay_is_labelled_lost_response(db_url, case_ref):
    inp = EffectInput(case_ref=case_ref, sku="KITE")
    with pytest.raises(SimTimeout):
        run(db_url, ScriptedSims(SimTimeout("x")), RESERVE, inp, Attempt(1, 13))
    out = run(
        db_url,
        ScriptedSims(ok("reservation_id", "res_9", replayed=True)),
        RESERVE,
        inp,
        Attempt(2, 13),
    )
    assert out.replayed is True
    assert [c["state"] for c in calls(db_url, case_ref)] == ["lost_response", "replayed"]


def test_attempt_left_in_flight_by_a_dead_worker_is_abandoned(db_url, case_ref):
    inp = EffectInput(case_ref=case_ref, sku="KITE", upstream_ref="res_1")

    class Dies:
        async def call(self, *a):
            raise SystemExit  # stands in for SIGKILL: nothing after the call runs

    with pytest.raises(SystemExit):
        run(db_url, Dies(), BUILD, inp, Attempt(1, 13))
    assert [c["state"] for c in calls(db_url, case_ref)] == ["in_flight"]
    run(db_url, ScriptedSims(ok("build_id", "bld_1", replayed=True)), BUILD, inp, Attempt(2, 13))
    assert [c["state"] for c in calls(db_url, case_ref)] == ["abandoned", "replayed"]


def test_payloads():
    assert payload_for(BUILD, EffectInput(case_ref="A", sku="KITE", upstream_ref="res_1")) == {
        "case_ref": "A",
        "sku": "KITE",
        "qty": 1,
        "reservation_ref": "res_1",
    }
    assert payload_for(RELEASE, UndoInput(case_ref="A", target_ref="res_1")) == {
        "case_ref": "A",
        "reservation_id": "res_1",
    }
