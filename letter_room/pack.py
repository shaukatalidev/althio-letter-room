"""Run a flag pack end to end: reset → submit every letter → approve every approval → wait →
export the logs → digest.py. Used by scripts/run_pack.py and the pack-runner test.

The Hatchet namespace is read from the environment when the client is first built, so the
caller sets HATCHET_CLIENT_NAMESPACE before importing this module's Hatchet-facing parts.
"""

import json
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from letter_room import approvals
from letter_room.admin import reset_app
from letter_room.db.conn import connect
from letter_room.db.migrate import migrate
from letter_room.devstack import Stack
from letter_room.letters import submit_letter
from letter_room.outbox import Dispatcher
from letter_room.sims.export import export_logs

PACK_ELF = "pack-runner"  # the pack scripts every approval as approve


@dataclass
class Pack:
    pack_id: str
    catalog: list[dict]
    letters: list[dict]
    faults: list[dict]
    digest: Path | None

    @classmethod
    def load(cls, pack_dir: Path) -> "Pack":
        catalog = json.loads((pack_dir / "catalog.json").read_text())
        schedule = json.loads((pack_dir / "fault_schedule.json").read_text())
        letters = [
            json.loads(line)
            for line in (pack_dir / "flag_letters.jsonl").read_text().splitlines()
            if line.strip()
        ]
        digest = pack_dir / "digest.py"
        return cls(
            catalog["pack_id"],
            catalog["items"],
            letters,
            schedule["faults"],
            digest if digest.exists() else None,
        )


@dataclass
class PackResult:
    outcomes: dict[str, str] = field(default_factory=dict)
    unfinished: list[str] = field(default_factory=list)
    faults_not_fired: list[str] = field(default_factory=list)
    approvals_given: int = 0
    worker_deaths: int = 0
    seconds: float = 0.0
    log_counts: dict[str, int] = field(default_factory=dict)
    replies: dict[str, int] = field(default_factory=dict)  # by how each reply was written
    digest_output: str = ""
    flag: str | None = None


def _wait_for_replies(db_url: str, n: int, timeout_s: float) -> None:
    """A booked letter's confirmation is written after its outcome, so give it a moment."""
    deadline = time.monotonic() + timeout_s
    with connect(db_url, autocommit=True) as conn:
        while time.monotonic() < deadline:
            if conn.execute("SELECT count(*) AS n FROM app.replies").fetchone()["n"] >= n:
                return
            time.sleep(0.5)


def ensure_database(base_url: str, name: str) -> str:
    """A database next to the main one, created if missing and migrated. Returns its URL."""
    with psycopg.connect(base_url, autocommit=True) as admin:
        if not admin.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone():
            admin.execute(f'CREATE DATABASE "{name}"')
    url = make_conninfo(**{**conninfo_to_dict(base_url), "dbname": name})
    migrate(url)
    return url


def run_pack(
    pack: Pack,
    logs_dir: Path,
    db_url: str,
    process_logs: Path,
    *,
    timeout_s: float = 900,
    say=print,
    stack_kwargs: dict | None = None,
) -> PackResult:
    result = PackResult()
    started = time.monotonic()
    with connect(db_url) as conn:
        reset_app(conn, pack.catalog)
    with Stack(db_url, process_logs, **(stack_kwargs or {})) as stack:
        stack.reset_sims(pack.catalog, pack.faults)
        with connect(db_url, autocommit=True) as conn:
            for letter in pack.letters:
                submit_letter(conn, letter["case_ref"], letter["child"], letter["body"], "pack")
        say(f"Submitted {len(pack.letters)} letters. Faults armed: {len(pack.faults)}.")
        dispatcher = Dispatcher(db_url).start()
        try:
            result.approvals_given = _drive(db_url, len(pack.letters), timeout_s, say)
            _wait_for_replies(db_url, len(pack.letters), timeout_s=120)
        finally:
            dispatcher.stop()
        result.worker_deaths = stack.worker_deaths()

    with connect(db_url) as conn:
        result.outcomes = {
            r["case_ref"]: r["outcome"]
            for r in conn.execute("SELECT case_ref, outcome FROM app.outcomes").fetchall()
        }
        result.unfinished = sorted(
            r["case_ref"]
            for r in conn.execute(
                """SELECT l.case_ref FROM app.letters l
                   LEFT JOIN app.outcomes o USING (case_ref) WHERE o.case_ref IS NULL"""
            ).fetchall()
        )
        result.faults_not_fired = [
            r["id"]
            for r in conn.execute(
                "SELECT id FROM sim.faults WHERE source = 'schedule' AND fired_at IS NULL ORDER BY id"
            ).fetchall()
        ]
        result.log_counts = export_logs(conn, logs_dir)
        result.replies = {
            r["source"]: r["n"]
            for r in conn.execute(
                """SELECT coalesce(e.payload->>'prompt_version', 'unknown')
                          || coalesce(' (' || (e.payload->>'fallback') || ')', '') AS source,
                          count(*) AS n
                   FROM app.events e WHERE e.type = 'reply.written'
                   GROUP BY 1 ORDER BY 1"""
            ).fetchall()
        }
    result.seconds = time.monotonic() - started

    if pack.digest:
        out = subprocess.run(
            [sys.executable, "-I", str(pack.digest), "--pack", str(pack.digest.parent)]
            + ["--logs", str(logs_dir)],
            capture_output=True,
            text=True,
            check=False,
        )
        result.digest_output = (out.stdout + out.stderr).strip()
        m = re.search(r"LR-[A-Z0-9]{4}-[A-Z0-9]{4}-[A-Z0-9]{4}", result.digest_output)
        result.flag = m.group(0) if m else None
    return result


def _drive(db_url: str, total: int, timeout_s: float, say) -> int:
    """Approve whatever is waiting, until every letter has an outcome or time runs out."""
    deadline = time.monotonic() + timeout_s
    approved, last = 0, None
    with connect(db_url, autocommit=True) as conn:
        while time.monotonic() < deadline:
            for row in conn.execute(
                "SELECT id FROM app.approvals WHERE status = 'open' ORDER BY created_at"
            ).fetchall():
                if approvals.decide(conn, str(row["id"]), "approved", PACK_ELF).won:
                    approved += 1
            counts = {
                r["status"]: r["n"]
                for r in conn.execute(
                    "SELECT status, count(*) AS n FROM app.letters GROUP BY status ORDER BY status"
                ).fetchall()
            }
            done = conn.execute("SELECT count(*) AS n FROM app.outcomes").fetchone()["n"]
            if counts != last:
                say(f"  {time.monotonic() - deadline + timeout_s:5.0f}s  {counts}")
                last = counts
            if done >= total:
                break
            time.sleep(0.5)
    return approved
