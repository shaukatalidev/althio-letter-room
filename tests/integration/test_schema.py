"""The schema's own guarantees: what the database refuses, regardless of app code."""

import psycopg
import pytest
from psycopg import errors

from letter_room.db.conn import connect
from letter_room.db.migrate import migrate


def _fails(db, sql, params=(), exc=psycopg.errors.IntegrityError):
    with pytest.raises(exc), db.transaction():
        db.execute(sql, params)


def _letter(db, ref="NP-0001"):
    db.execute(
        "INSERT INTO app.letters (case_ref, child_name, body) VALUES (%s, 'Test', 'a kite please')",
        (ref,),
    )
    return ref


def _plan(db, ref):
    db.execute("INSERT INTO app.catalog (sku, name) VALUES ('KITE', 'Kite') ON CONFLICT DO NOTHING")
    rid = db.execute(
        """INSERT INTO app.readings (case_ref, prompt_version, model, llm_mode, input_hash,
               output, category, grantable, confidence, reasoning_summary)
           VALUES (%s, 'v1', 'fake', 'fake', 'h', '{}', 'clear', true, 0.9, 'asks for a kite')
           RETURNING id""",
        (ref,),
    ).fetchone()["id"]
    db.execute(
        "INSERT INTO app.plans (case_ref, reading_id, decision, policy_version) VALUES (%s, %s, 'grant', 'p1')",
        (ref, rid),
    )
    db.execute(
        "INSERT INTO app.plan_items (case_ref, line_no, sku, asked_for) VALUES (%s, 0, 'KITE', 'a kite')",
        (ref,),
    )


# --- migrations --------------------------------------------------------------


def test_migrate_is_idempotent(db_url):
    assert migrate(db_url) == []


# --- sim ---------------------------------------------------------------------


def test_call_counter_hands_out_sequential_numbers(db):
    bump = """WITH c AS (UPDATE sim.call_counters SET calls = calls + 1
                         WHERE service = 'sleigh' RETURNING calls)
              INSERT INTO sim.calls (service, call_no, endpoint)
              SELECT 'sleigh', calls, '/book' FROM c RETURNING call_no"""
    assert [db.execute(bump).fetchone()["call_no"] for _ in range(3)] == [1, 2, 3]


def test_one_effect_per_idempotency_key(db):
    ins = """INSERT INTO sim.effects (service, op, case_ref, sku, qty, idem_key, call_no)
             VALUES ('stockroom', 'reserve', 'NP-0001', 'KITE', 1, 'NP-0001:stockroom:reserve:0', %s)"""
    db.execute(ins, (1,))
    _fails(db, ins, (2,))


def test_effect_op_must_match_service(db):
    _fails(
        db,
        """INSERT INTO sim.effects (service, op, case_ref, sku, qty, idem_key, call_no)
           VALUES ('sleigh', 'reserve', 'NP-0001', 'KITE', 1, 'k', 1)""",
    )


def test_cannot_reserve_more_than_stock(db):
    db.execute(
        "INSERT INTO sim.inventory (sku, name, stock_total) VALUES ('SCHEMA-TEST', 'Kite', 1)"
    )
    db.execute("UPDATE sim.inventory SET reserved = reserved + 1 WHERE sku = 'SCHEMA-TEST'")
    _fails(db, "UPDATE sim.inventory SET reserved = reserved + 1 WHERE sku = 'SCHEMA-TEST'")


def test_one_scheduled_fault_per_service_call(db):
    ins = """INSERT INTO sim.faults (id, service, fault, trigger, call_no, source)
             VALUES (%s, 'workshop', 'error', 'at_call', 3, 'schedule')"""
    db.execute(ins, ("f-a",))
    _fails(db, ins, ("f-b",))


def test_at_call_fault_needs_a_call_number(db):
    _fails(
        db,
        """INSERT INTO sim.faults (id, service, fault, trigger, source)
           VALUES ('f-x', 'workshop', 'error', 'at_call', 'schedule')""",
    )


# --- app ---------------------------------------------------------------------


def test_plan_is_frozen(db):
    ref = _letter(db)
    _plan(db, ref)
    _fails(db, "UPDATE app.plans SET decision = 'refuse' WHERE case_ref = %s", (ref,))
    _fails(db, "UPDATE app.plan_items SET line_no = 1 WHERE case_ref = %s", (ref,))
    _fails(db, "DELETE FROM app.plan_items WHERE case_ref = %s", (ref,))


def test_plan_item_must_be_a_catalog_sku(db):
    ref = _letter(db)
    _plan(db, ref)
    _fails(
        db,
        "INSERT INTO app.plan_items (case_ref, line_no, sku, asked_for) VALUES (%s, 1, 'DRAGON', 'a dragon')",
        (ref,),
        errors.ForeignKeyViolation,
    )


def test_outcome_is_written_once(db):
    ref = _letter(db)
    ins = "INSERT INTO app.outcomes (case_ref, outcome, sku) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING"
    db.execute(ins, (ref, "booked", "KITE"))
    db.execute(ins, (ref, "refused", None))
    assert db.execute(
        "SELECT outcome FROM app.outcomes WHERE case_ref = %s", (ref,)
    ).fetchone() == {"outcome": "booked"}
    _fails(db, "UPDATE app.outcomes SET outcome = 'refused' WHERE case_ref = %s", (ref,))


def test_refused_outcome_has_no_sku(db):
    ref = _letter(db)
    _fails(
        db,
        "INSERT INTO app.outcomes (case_ref, outcome, sku) VALUES (%s, 'refused', 'KITE')",
        (ref,),
    )


APPROVAL = """INSERT INTO app.approvals (case_ref, reason_code, question, proposed_action, context,
                  remind_at, escalate_at, due_at)
              VALUES (%s, 'low_confidence', 'Which toy?', '{}', '{}',
                  now() + interval '2h', now() + interval '8h', now() + interval '24h')
              RETURNING id"""


def test_one_open_approval_per_letter(db):
    ref = _letter(db)
    db.execute(APPROVAL, (ref,))
    _fails(db, APPROVAL, (ref,))


def test_first_elf_decision_wins(db):
    ref = _letter(db)
    aid = db.execute(APPROVAL, (ref,)).fetchone()["id"]
    decide = """UPDATE app.approvals SET status = %s, decided_by = %s, decided_at = now()
                WHERE id = %s AND status = 'open'"""
    assert db.execute(decide, ("approved", "Pip", aid)).rowcount == 1
    assert db.execute(decide, ("rejected", "Holly", aid)).rowcount == 0
    row = db.execute(
        "SELECT status, decided_by FROM app.approvals WHERE id = %s", (aid,)
    ).fetchone()
    assert row == {"status": "approved", "decided_by": "Pip"}


def test_decided_approval_needs_a_decider(db):
    ref = _letter(db)
    aid = db.execute(APPROVAL, (ref,)).fetchone()["id"]
    _fails(
        db, "UPDATE app.approvals SET status = 'approved', decided_at = now() WHERE id = %s", (aid,)
    )


def test_outbox_dedupes_run_triggers(db):
    ins = "INSERT INTO app.outbox (kind, dedupe_key, payload) VALUES ('trigger_run', 'trigger_run:NP-0001', '{}')"
    db.execute(ins)
    _fails(db, ins)


def test_event_insert_notifies_listeners(db_url):
    with connect(db_url, autocommit=True) as listener, connect(db_url, autocommit=True) as writer:
        listener.execute("LISTEN letter_events")
        writer.execute(
            "INSERT INTO app.events (type, actor, payload) VALUES ('letter.received', 'system', '{}')"
        )
        note = next(listener.notifies(timeout=5))
        assert '"type" : "letter.received"' in note.payload
