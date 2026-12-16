"""Tool tasks end to end: Hatchet worker subprocess → real simulator processes → Postgres.

Each test arms a fault, runs one task through Hatchet, and checks the three things that
matter: the task's result, what the desk will show (app.tool_calls), and that the service
committed the effect exactly once (sim.effects).
"""

import httpx
import pytest

from letter_room.db.conn import connect

pytestmark = pytest.mark.hatchet

CATALOG = [{"sku": "KITE", "name": "Kite", "stock": 3}]


@pytest.fixture
def tasks(worker):
    from letter_room.workflows import tools  # imported after the test namespace is set

    return tools


@pytest.fixture
def case_ref(db_url, sim_urls, request):
    for url in sim_urls.values():
        httpx.post(url + "/admin/reset", json={"catalog": CATALOG, "faults": []}).raise_for_status()
    ref = f"NP-H{abs(hash(request.node.name)) % 100000:05d}"
    with connect(db_url) as conn:
        conn.execute("DELETE FROM app.tool_calls WHERE case_ref = %s", (ref,))
        conn.execute("DELETE FROM app.steps WHERE case_ref = %s", (ref,))
        conn.execute("DELETE FROM app.events WHERE case_ref = %s", (ref,))
        conn.execute(
            """INSERT INTO app.letters (case_ref, child_name, body) VALUES (%s, 'Test', 'a kite')
               ON CONFLICT DO NOTHING""",
            (ref,),
        )
        conn.commit()
    return ref


def arm(sim_urls, service, fault):
    httpx.post(sim_urls[service] + "/admin/faults", json={"fault": fault}).raise_for_status()


def states(db_url, case_ref, step=None):
    with connect(db_url) as conn:
        rows = conn.execute(
            """SELECT state FROM app.tool_calls WHERE case_ref = %s AND (%s::text IS NULL OR step = %s)
               ORDER BY id""",
            (case_ref, step, step),
        ).fetchall()
    return [r["state"] for r in rows]


def effects(db_url, case_ref, service):
    with connect(db_url) as conn:
        rows = conn.execute(
            "SELECT op FROM sim.effects WHERE case_ref = %s AND service = %s ORDER BY id",
            (case_ref, service),
        ).fetchall()
    return [r["op"] for r in rows]


def effect_input(case_ref, **kw):
    from letter_room.workflows.models import EffectInput

    return EffectInput(case_ref=case_ref, sku="KITE", **kw)


def test_reserve_build_book(tasks, db_url, case_ref):
    r = tasks.stockroom_reserve.run(effect_input(case_ref))
    b = tasks.workshop_build.run(effect_input(case_ref, upstream_ref=r.external_ref))
    k = tasks.sleigh_book.run(effect_input(case_ref, upstream_ref=b.external_ref))
    assert (r.replayed, b.replayed, k.replayed) == (False, False, False)
    assert k.external_ref.startswith("bkg_")
    assert states(db_url, case_ref) == ["ok", "ok", "ok"]
    for service, op in [("stockroom", "reserve"), ("workshop", "build"), ("sleigh", "book")]:
        assert effects(db_url, case_ref, service) == [op]


@pytest.mark.parametrize(
    ("fault", "expected_states", "replayed"),
    [
        ("error", ["error", "ok"], False),
        ("timeout", ["timeout", "ok"], False),
        ("rate_limit", ["rate_limited", "ok"], False),
        ("slow", ["ok"], False),
        ("lose_response_after_commit", ["lost_response", "replayed"], True),
    ],
)
def test_each_fault_settles_to_one_effect(
    tasks, db_url, sim_urls, case_ref, fault, expected_states, replayed
):
    arm(sim_urls, "stockroom", fault)
    out = tasks.stockroom_reserve.run(effect_input(case_ref))
    assert out.replayed is replayed
    assert states(db_url, case_ref) == expected_states
    assert effects(db_url, case_ref, "stockroom") == ["reserve"]


def test_rejection_fails_fast_without_retries(tasks, db_url, case_ref):
    with pytest.raises(Exception, match="out_of_stock|rejected"):
        tasks.stockroom_reserve.run(effect_input(case_ref, qty=99))
    assert states(db_url, case_ref) == ["rejected"]
    assert effects(db_url, case_ref, "stockroom") == []


def test_compensation_releases_the_reservation(tasks, db_url, case_ref):
    from letter_room.workflows.models import UndoInput

    r = tasks.stockroom_reserve.run(effect_input(case_ref))
    out = tasks.stockroom_release.run(UndoInput(case_ref=case_ref, target_ref=r.external_ref))
    assert out.external_ref == r.external_ref
    assert effects(db_url, case_ref, "stockroom") == ["reserve", "release"]


def test_worker_killed_after_commit_resumes_without_doing_it_twice(
    tasks, worker, db_url, sim_urls, case_ref
):
    arm(sim_urls, "workshop", "kill_worker_after_commit")
    ref = tasks.workshop_build.run(effect_input(case_ref), wait_for_result=False)

    assert worker.wait_for_death(timeout=30) == -9  # the worker SIGKILLed itself
    assert effects(db_url, case_ref, "workshop") == ["build"]  # committed before it died
    worker.start()

    out = ref.result()
    replayed = out["replayed"] if isinstance(out, dict) else out.replayed
    assert replayed is True
    assert states(db_url, case_ref) == ["abandoned", "replayed"]
    assert effects(db_url, case_ref, "workshop") == ["build"]
