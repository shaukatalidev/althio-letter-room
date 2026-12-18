"""What the desk reads. Plain SQL over the app schema; the API shapes nothing else."""

from datetime import UTC, datetime

from psycopg import Connection

from letter_room.api import copy

VIEWS = {
    "needs-you": ("awaiting_elf", "stuck"),
    "in-flight": ("received", "reading", "granting"),
    "done": ("booked", "refused"),
}
VIEWS["all"] = tuple(s for v in VIEWS.values() for s in v)

STEP_ORDER = [
    "read",
    "decide",
    "approval",
    "reserve",
    "build",
    "book",
    "cancel_booking",
    "cancel_build",
    "release",
    "finalize",
]

# The wish in plain words: the frozen plan's toys, else what the reader heard, else the letter.
_WISH = """
    COALESCE(
      (SELECT string_agg(CASE WHEN pi.qty > 1 THEN pi.qty || ' × ' ELSE '' END
                         || COALESCE(c.name, pi.sku, pi.asked_for), ', ' ORDER BY pi.line_no)
         FROM app.plan_items pi LEFT JOIN app.catalog c ON c.sku = pi.sku
        WHERE pi.case_ref = l.case_ref),
      (SELECT string_agg(i->>'asked_for', ', ')
         FROM app.readings r, jsonb_array_elements(r.output->'items') i
        WHERE r.id = (SELECT max(id) FROM app.readings WHERE case_ref = l.case_ref)),
      left(l.body, 80)
    )"""

_LAST_CALL = """
    LEFT JOIN LATERAL (
      SELECT t.service, t.op, t.state, t.attempt, t.started_at
        FROM app.tool_calls t WHERE t.case_ref = l.case_ref ORDER BY t.id DESC LIMIT 1
    ) lc ON true"""


def letters(conn: Connection, view: str, q: str | None, limit: int = 200) -> dict:
    statuses = list(VIEWS[view])
    where = "l.status = ANY(%(statuses)s)"
    if q:
        where += """ AND (l.case_ref ILIKE %(q)s OR l.child_name ILIKE %(q)s
                     OR l.body ILIKE %(q)s)"""
    rows = conn.execute(
        f"""SELECT l.case_ref, l.child_name, l.status, l.status_detail, l.received_at,
                   l.updated_at, o.outcome, {_WISH} AS wish,
                   a.id AS approval_id, a.due_at, a.escalation_level,
                   lc.service AS lc_service, lc.op AS lc_op, lc.state AS lc_state,
                   lc.attempt AS lc_attempt, lc.started_at AS lc_started_at
              FROM app.letters l
              LEFT JOIN app.outcomes o USING (case_ref)
              LEFT JOIN app.approvals a ON a.case_ref = l.case_ref AND a.status = 'open'
              {_LAST_CALL}
             WHERE {where}
             ORDER BY (l.status = 'stuck') DESC, a.due_at NULLS LAST,
                      CASE WHEN l.status IN ('booked', 'refused') THEN l.updated_at END DESC,
                      l.received_at DESC
             LIMIT %(limit)s""",
        {"statuses": statuses, "q": f"%{q}%" if q else None, "limit": limit},
    ).fetchall()
    now = datetime.now(UTC)
    out = []
    for r in rows:
        last = None
        if r["lc_service"]:
            last = {
                "service": r["lc_service"],
                "op": r["lc_op"],
                "state": r["lc_state"],
                "attempt": r["lc_attempt"],
                "started_at": r["lc_started_at"],
            }
        out.append(
            {
                "case_ref": r["case_ref"],
                "child_name": r["child_name"],
                "status": r["status"],
                "status_line": copy.status_line(r, last, now),
                "wish": r["wish"],
                "outcome": r["outcome"],
                "received_at": r["received_at"],
                "updated_at": r["updated_at"],
                "approval_id": r["approval_id"],
                "due_at": r["due_at"],
                "escalation_level": r["escalation_level"],
            }
        )
    return {"view": view, "letters": out, "counts": counts(conn)}


def counts(conn: Connection) -> dict:
    rows = conn.execute("SELECT status, count(*) AS n FROM app.letters GROUP BY status").fetchall()
    by_status = {r["status"]: r["n"] for r in rows}
    return {v: sum(by_status.get(s, 0) for s in ss) for v, ss in VIEWS.items()}


def letter(conn: Connection, case_ref: str) -> dict | None:
    row = conn.execute(
        """SELECT l.case_ref, l.child_name, l.body, l.source, l.status, l.status_detail,
                  l.hatchet_run_id, l.received_at, l.updated_at
             FROM app.letters l WHERE l.case_ref = %s""",
        (case_ref,),
    ).fetchone()
    if row is None:
        return None
    one = lambda sql: conn.execute(sql, (case_ref,)).fetchone()
    many = lambda sql: conn.execute(sql, (case_ref,)).fetchall()

    plan = one(
        """SELECT decision, reading_id, policy_version, policy_rules, created_at
             FROM app.plans WHERE case_ref = %s"""
    )
    if plan:
        plan["items"] = many(
            """SELECT pi.line_no, pi.sku, c.name, pi.asked_for, pi.qty
                 FROM app.plan_items pi LEFT JOIN app.catalog c ON c.sku = pi.sku
                WHERE pi.case_ref = %s ORDER BY pi.line_no"""
        )
    readings = many(
        """SELECT id, prompt_version, model, llm_mode, output, category, confidence,
                  reasoning_summary, created_at
             FROM app.readings WHERE case_ref = %s ORDER BY id"""
    )
    for r in readings:
        r["frozen"] = bool(plan and plan["reading_id"] == r["id"])
        r["category_text"] = copy.CATEGORY.get(r["category"], r["category"])
        reason = r["output"].get("refusal_reason")
        r["refusal_text"] = copy.REFUSAL_REASON.get(reason) if reason else None

    calls = many(
        """SELECT id, step, line_no, service, op, idem_key, attempt, state, http_status,
                  error_code, error_message, latency_ms, next_retry_at, started_at,
                  finished_at
             FROM app.tool_calls WHERE case_ref = %s ORDER BY id"""
    )
    now = datetime.now(UTC)
    for c in calls:
        c["state_text"] = copy.CALL_STATE.get(c["state"], c["state"])
        c["line"] = copy.call_line(c, now)
    steps = many(
        """SELECT step, line_no, state, attempts, external_ref, last_error, detail,
                  started_at, finished_at, updated_at
             FROM app.steps WHERE case_ref = %s"""
    )
    for s in steps:
        s["calls"] = [c for c in calls if c["step"] == s["step"] and c["line_no"] == s["line_no"]]
    steps.sort(
        key=lambda s: (
            STEP_ORDER.index(s["step"]) if s["step"] in STEP_ORDER else 99,
            s["line_no"],
        )
    )
    last_call = next((c for c in reversed(calls)), None)
    return {
        **row,
        "status_line": copy.status_line(row, last_call, now),
        "plan": plan,
        "readings": readings,
        "steps": steps,
        "approvals": many(
            """SELECT id, reason_code, question, proposed_action, status, decided_by,
                      decided_at, note, remind_at, escalate_at, due_at, escalation_level,
                      created_at
                 FROM app.approvals WHERE case_ref = %s ORDER BY created_at"""
        ),
        "reply": one(
            "SELECT kind, body, prompt_version, created_at FROM app.replies WHERE case_ref = %s"
        ),
        "outcome": one("SELECT outcome, sku, recorded_at FROM app.outcomes WHERE case_ref = %s"),
        "events": many(
            """SELECT id, type, actor, payload, created_at
                 FROM app.events WHERE case_ref = %s ORDER BY id DESC LIMIT 200"""
        ),
    }


def tool_call(conn: Connection, case_ref: str, call_id: int) -> dict | None:
    row = conn.execute(
        """SELECT * FROM app.tool_calls WHERE case_ref = %s AND id = %s""", (case_ref, call_id)
    ).fetchone()
    if row is None:
        return None
    row["state_text"] = copy.CALL_STATE.get(row["state"], row["state"])
    # Every attempt under the same key: the whole story of this one effect.
    row["attempts"] = conn.execute(
        """SELECT id, attempt, state, http_status, error_code, error_message, latency_ms,
                  started_at, finished_at
             FROM app.tool_calls WHERE idem_key = %s ORDER BY id""",
        (row["idem_key"],),
    ).fetchall()
    for a in row["attempts"]:
        a["state_text"] = copy.CALL_STATE.get(a["state"], a["state"])
    return row


_APPROVAL = """
    SELECT a.id, a.case_ref, a.reason_code, a.question, a.proposed_action, a.context,
           a.status, a.decided_by, a.decided_at, a.note, a.remind_at, a.escalate_at,
           a.due_at, a.escalation_level, a.created_at, l.child_name, l.body,
           l.status AS letter_status
      FROM app.approvals a JOIN app.letters l USING (case_ref)"""


def approvals(conn: Connection, status: str = "open") -> list[dict]:
    if status == "all":
        return conn.execute(_APPROVAL + " ORDER BY a.created_at DESC LIMIT 200").fetchall()
    return conn.execute(_APPROVAL + " WHERE a.status = %s ORDER BY a.due_at", (status,)).fetchall()


def approval(conn: Connection, approval_id: str) -> dict | None:
    return conn.execute(_APPROVAL + " WHERE a.id = %s", (approval_id,)).fetchone()


def events_after(conn: Connection, last_id: int, limit: int = 500) -> list[dict]:
    return conn.execute(
        """SELECT id, case_ref, type FROM app.events WHERE id > %s ORDER BY id LIMIT %s""",
        (last_id, limit),
    ).fetchall()
