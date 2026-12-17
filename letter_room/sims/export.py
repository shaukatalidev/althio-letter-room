"""Export a run as digest.py's log files: the simulators' committed effects, the faults
that fired, and each letter's outcome.

outcomes.jsonl comes from app.outcomes, which is write-once, so each letter has exactly
one line however many times its workflow replayed.

python -m letter_room.sims.export --out run_logs/
"""

import argparse
import json
import sys
from pathlib import Path

import psycopg

from letter_room.db.conn import connect
from letter_room.sims.config import SERVICES


def export_logs(conn: psycopg.Connection, out_dir: Path) -> dict[str, int]:
    """Write <service>.jsonl, faults.jsonl and outcomes.jsonl. Returns the line count per file."""
    out_dir.mkdir(parents=True, exist_ok=True)
    counts: dict[str, int] = {}
    for service in SERVICES:
        rows = conn.execute(
            "SELECT op, case_ref, sku, qty FROM sim.effects WHERE service = %s ORDER BY id",
            (service,),
        ).fetchall()
        counts[service] = _write(out_dir / f"{service}.jsonl", rows)
    fired = conn.execute(
        "SELECT id FROM sim.faults WHERE fired_at IS NOT NULL ORDER BY fired_at, id"
    ).fetchall()
    counts["faults"] = _write(out_dir / "faults.jsonl", fired)
    outcomes = conn.execute(
        "SELECT case_ref, outcome FROM app.outcomes ORDER BY recorded_at, case_ref"
    ).fetchall()
    counts["outcomes"] = _write(out_dir / "outcomes.jsonl", outcomes)
    return counts


def _write(path: Path, rows: list[dict]) -> int:
    path.write_text("".join(json.dumps(dict(r)) + "\n" for r in rows))
    return len(rows)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default="run_logs")
    args = ap.parse_args(argv)
    with connect() as conn:
        counts = export_logs(conn, Path(args.out))
    print(", ".join(f"{k}: {v}" for k, v in counts.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
