"""The transactional outbox: work for Hatchet is committed with the data it is about, then sent.

A letter and its `trigger_run` row are written in one transaction, and so are an Elf's
decision and its `push_event` row. The dispatcher sends due rows and marks them sent. A
crash anywhere leaves a row unsent, never lost, so it is sent again later:

- a second `trigger_run` for a live letter raises IdempotencyCollisionError, which counts
  as sent (we take the existing run's id);
- a second `elf:decision` event carries the same decision, and the letter has already
  stopped listening once the first one arrived.

Run alone with: python -m letter_room.outbox
"""

import logging
import sys
import threading
from typing import Protocol

from psycopg import Connection
from psycopg.types.json import Jsonb

from letter_room.db.conn import connect

log = logging.getLogger("letter_room.outbox")

MAX_BACKOFF_S = 300


class Sender(Protocol):
    def send(self, kind: str, payload: dict) -> str | None:
        """Send one row. Returns the Hatchet run id for trigger_run, else None."""


def enqueue(conn: Connection, kind: str, dedupe_key: str, payload: dict) -> bool:
    """Add a row in the caller's transaction. False if that dedupe key is already queued."""
    row = conn.execute(
        """INSERT INTO app.outbox (kind, dedupe_key, payload) VALUES (%s, %s, %s)
           ON CONFLICT (dedupe_key) DO NOTHING RETURNING id""",
        (kind, dedupe_key, Jsonb(payload)),
    ).fetchone()
    return row is not None


def dispatch_once(conn: Connection, sender: Sender, batch: int = 50) -> int:
    """Send up to `batch` due rows, one transaction each. Returns how many were sent.

    The row stays locked (FOR UPDATE SKIP LOCKED) while it is sent, so two dispatchers
    never send the same row at the same time."""
    sent = 0
    for _ in range(batch):
        with conn.transaction():
            row = conn.execute(
                """SELECT id, kind, payload, attempts FROM app.outbox
                   WHERE sent_at IS NULL AND available_at <= now()
                   ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED"""
            ).fetchone()
            if row is None:
                break
            try:
                run_id = sender.send(row["kind"], row["payload"])
            except Exception as e:  # noqa: BLE001  any failure: back off and retry
                delay = min(2 ** row["attempts"], MAX_BACKOFF_S)
                log.warning("outbox %s failed (try %s): %s", row["id"], row["attempts"] + 1, e)
                conn.execute(
                    """UPDATE app.outbox SET attempts = attempts + 1, last_error = %s,
                           available_at = now() + make_interval(secs => %s)
                       WHERE id = %s""",
                    (str(e)[:500], delay, row["id"]),
                )
                continue
            conn.execute(
                "UPDATE app.outbox SET sent_at = now(), attempts = attempts + 1 WHERE id = %s",
                (row["id"],),
            )
            if row["kind"] == "trigger_run" and run_id:
                conn.execute(
                    "UPDATE app.letters SET hatchet_run_id = %s WHERE case_ref = %s",
                    (run_id, row["payload"]["case_ref"]),
                )
            sent += 1
    return sent


class HatchetSender:
    """Sends outbox rows to Hatchet. Imports the workflow lazily so the namespace env var,
    which the Hatchet client reads when it is built, can be set first."""

    def send(self, kind: str, payload: dict) -> str | None:
        from hatchet_sdk import IdempotencyCollisionError

        from letter_room.workflows.client import hatchet

        if kind == "push_event":
            hatchet.events.push(payload["key"], payload["data"], scope=payload["scope"])
            return None

        from letter_room.workflows.letter import letter
        from letter_room.workflows.models import LetterInput

        inp = LetterInput(**{k: payload[k] for k in LetterInput.model_fields})
        try:
            return letter.run(inp, wait_for_result=False).workflow_run_id
        except IdempotencyCollisionError as e:
            return e.existing_run_external_id


class Dispatcher:
    """Polls the outbox on a background thread."""

    def __init__(self, db_url: str | None = None, sender: Sender | None = None, every_s=0.5):
        self.db_url = db_url
        self.sender = sender or HatchetSender()
        self.every_s = every_s
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def run(self) -> None:
        with connect(self.db_url, autocommit=True) as conn:
            while not self._stop.is_set():
                try:
                    if dispatch_once(conn, self.sender):
                        continue
                except Exception:
                    log.exception("outbox dispatch failed")
                self._stop.wait(self.every_s)

    def start(self) -> "Dispatcher":
        self._thread = threading.Thread(target=self.run, name="outbox", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=10)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    d = Dispatcher()
    log.info("dispatching outbox rows")
    try:
        d.run()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
