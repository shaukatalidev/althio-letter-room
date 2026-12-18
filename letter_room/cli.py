"""Drive a running Letter Room by hand (start it with `python -m letter_room.devstack`).

python -m letter_room.cli reset                      # empty state, demo catalog
python -m letter_room.cli submit --child Ada "Please may I have a blue kite"
python -m letter_room.cli letters                    # every letter and its status
python -m letter_room.cli show NP-L1234              # one letter's timeline
python -m letter_room.cli approvals                  # open approvals
python -m letter_room.cli approve NP-L1234 [--reject] [--elf pip]
python -m letter_room.cli fault workshop kill_worker_after_commit   # arm the next call
"""

import argparse
import json
import os
import sys
import uuid
from pathlib import Path

import httpx

from letter_room import approvals
from letter_room.admin import reset_app
from letter_room.db.conn import connect
from letter_room.db.migrate import migrate
from letter_room.letters import submit_letter
from letter_room.settings import load_dotenv
from letter_room.sims.config import SERVICES

ROOT = Path(__file__).resolve().parents[1]
DEMO_CATALOG = Path(__file__).parent / "demo_catalog.json"
FAULTS = ("timeout", "error", "slow", "rate_limit", "lose_response_after_commit")


def sim_url(service: str) -> str:
    port = {"stockroom": 8101, "workshop": 8102, "sleigh": 8103}[service]
    return os.environ.get(f"{service.upper()}_URL", f"http://localhost:{port}")


def cmd_reset(args) -> None:
    catalog = json.loads(Path(args.catalog).read_text())["items"]
    migrate()
    # The simulators first: if they aren't running, nothing has been changed yet.
    for s in SERVICES:
        try:
            r = httpx.post(sim_url(s) + "/admin/reset", json={"catalog": catalog, "faults": []})
        except httpx.ConnectError:
            sys.exit(f"The {s} isn't running at {sim_url(s)}. Start the stack first (make up).")
        r.raise_for_status()
    with connect() as conn:
        reset_app(conn, catalog)
    print(f"Reset. Catalog: {', '.join(i['sku'] for i in catalog)}")


def cmd_submit(args) -> None:
    ref = args.ref or f"NP-L{uuid.uuid4().hex[:6].upper()}"
    with connect(autocommit=True) as conn:
        new = submit_letter(conn, ref, args.child, args.body, "manual")
    print(f"{ref} {'queued' if new else 'already on file'}")


def cmd_letters(args) -> None:
    with connect() as conn:
        rows = conn.execute(
            """SELECT l.case_ref, l.child_name, l.status, l.status_detail, o.outcome, o.sku
               FROM app.letters l LEFT JOIN app.outcomes o USING (case_ref)
               ORDER BY l.received_at"""
        ).fetchall()
    for r in rows:
        print(
            f"{r['case_ref']:<12} {r['child_name']:<10} {r['status']:<13} {r['status_detail'] or ''}"
        )


def cmd_show(args) -> None:
    with connect() as conn:
        letter = conn.execute(
            "SELECT * FROM app.letters WHERE case_ref = %s", (args.case_ref,)
        ).fetchone()
        if not letter:
            sys.exit(f"no letter {args.case_ref}")
        print(f"{letter['case_ref']}  {letter['child_name']}  [{letter['status']}]")
        print(f"  {letter['body']}\n")
        for e in conn.execute(
            """SELECT created_at, type, actor, payload FROM app.events
               WHERE case_ref = %s ORDER BY id""",
            (args.case_ref,),
        ):
            t = e["created_at"].astimezone().strftime("%H:%M:%S")
            print(f"  {t}  {e['type']:<20} {e['actor']:<10} {json.dumps(e['payload'])[:110]}")
        reply = conn.execute(
            "SELECT kind, body FROM app.replies WHERE case_ref = %s", (args.case_ref,)
        ).fetchone()
        if reply:
            print(f"\n  Reply ({reply['kind']}):\n    " + reply["body"].replace("\n", "\n    "))


def cmd_approvals(args) -> None:
    with connect() as conn:
        rows = conn.execute(
            """SELECT id, case_ref, question, escalation_level, due_at FROM app.approvals
               WHERE status = 'open' ORDER BY created_at"""
        ).fetchall()
    if not rows:
        print("No open approvals.")
    for r in rows:
        print(
            f"{r['case_ref']:<12} level {r['escalation_level']}  due {r['due_at'].astimezone():%H:%M}  {r['question']}"
        )


def cmd_approve(args) -> None:
    with connect() as conn:
        row = conn.execute(
            """SELECT id FROM app.approvals WHERE case_ref = %s OR id::text = %s
               ORDER BY created_at LIMIT 1""",
            (args.target, args.target),
        ).fetchone()
        if not row:
            sys.exit(f"no approval for {args.target}")
        decision = "rejected" if args.reject else "approved"
        r = approvals.decide(conn, str(row["id"]), decision, args.elf, args.note)
        conn.commit()
    print(f"{decision} by {args.elf}" if r.won else f"too late: already {r.status}")


def cmd_fault(args) -> None:
    r = httpx.post(sim_url(args.service) + "/admin/faults", json={"fault": args.fault})
    r.raise_for_status()
    print(f"{args.service}: next call gets {args.fault} ({r.json()['id']})")


def main(argv: list[str] | None = None) -> int:
    load_dotenv(ROOT / ".env")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("reset")
    p.add_argument("--catalog", default=str(DEMO_CATALOG))
    p.set_defaults(fn=cmd_reset)
    p = sub.add_parser("submit")
    p.add_argument("--child", required=True)
    p.add_argument("--ref")
    p.add_argument("body")
    p.set_defaults(fn=cmd_submit)
    sub.add_parser("letters").set_defaults(fn=cmd_letters)
    p = sub.add_parser("show")
    p.add_argument("case_ref")
    p.set_defaults(fn=cmd_show)
    sub.add_parser("approvals").set_defaults(fn=cmd_approvals)
    p = sub.add_parser("approve")
    p.add_argument("target", help="case ref or approval id")
    p.add_argument("--reject", action="store_true")
    p.add_argument("--elf", default="pip")
    p.add_argument("--note")
    p.set_defaults(fn=cmd_approve)
    p = sub.add_parser("fault")
    p.add_argument("service", choices=SERVICES)
    p.add_argument("fault", choices=(*FAULTS, "kill_worker_after_commit"))
    p.set_defaults(fn=cmd_fault)
    args = ap.parse_args(argv)
    args.fn(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
