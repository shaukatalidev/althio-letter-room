"""The outbox: a letter and its run trigger commit together, and each row is sent once."""

import threading
import uuid

import pytest

from letter_room.db.conn import connect
from letter_room.letters import seed_catalog, submit_letter
from letter_room.outbox import dispatch_once


class RecordingSender:
    def __init__(self, fail_times: int = 0) -> None:
        self.sent: list[tuple[str, dict]] = []
        self.fail_times = fail_times
        self.lock = threading.Lock()

    def send(self, kind, payload):
        with self.lock:
            if self.fail_times:
                self.fail_times -= 1
                raise ConnectionError("hatchet unreachable")
            self.sent.append((kind, payload))
        return f"run-{payload.get('case_ref')}"


@pytest.fixture
def conn(db_url):
    with connect(db_url, autocommit=True) as c:
        c.execute("TRUNCATE app.outbox")
        seed_catalog(c, [{"sku": "OB-KITE", "name": "Kite"}])
        yield c


def ref() -> str:
    return f"NP-O{uuid.uuid4().hex[:6].upper()}"


def test_letter_and_trigger_commit_together(conn):
    r = ref()
    assert submit_letter(conn, r, "Ada", "a kite please", "manual")
    row = conn.execute(
        "SELECT kind, payload FROM app.outbox WHERE dedupe_key = %s", (f"trigger_run:{r}",)
    ).fetchone()
    assert row["kind"] == "trigger_run"
    assert row["payload"]["case_ref"] == r and row["payload"]["source"] == "manual"


def test_a_failed_insert_leaves_neither(conn):
    r = ref()
    with pytest.raises(RuntimeError), conn.transaction():
        submit_letter(conn, r, "Ada", "a kite please", "manual")
        raise RuntimeError("crash before commit")
    assert conn.execute("SELECT 1 FROM app.letters WHERE case_ref = %s", (r,)).fetchone() is None
    assert conn.execute("SELECT 1 FROM app.outbox").fetchone() is None


def test_submitting_twice_queues_one_run(conn):
    r = ref()
    assert submit_letter(conn, r, "Ada", "a kite please", "manual")
    assert not submit_letter(conn, r, "Ada", "a different body", "manual")
    assert conn.execute("SELECT count(*) AS n FROM app.outbox").fetchone()["n"] == 1


def test_dispatch_sends_once_and_records_the_run(conn):
    r = ref()
    submit_letter(conn, r, "Ada", "a kite please", "manual")
    sender = RecordingSender()
    assert dispatch_once(conn, sender) == 1
    assert dispatch_once(conn, sender) == 0
    assert [k for k, _ in sender.sent] == ["trigger_run"]
    letter = conn.execute(
        "SELECT hatchet_run_id FROM app.letters WHERE case_ref = %s", (r,)
    ).fetchone()
    assert letter["hatchet_run_id"] == f"run-{r}"


def test_a_failed_send_backs_off_and_is_retried(conn):
    r = ref()
    submit_letter(conn, r, "Ada", "a kite please", "manual")
    sender = RecordingSender(fail_times=1)
    assert dispatch_once(conn, sender) == 0
    row = conn.execute("SELECT attempts, last_error, sent_at FROM app.outbox").fetchone()
    assert (row["attempts"], row["sent_at"]) == (1, None)
    assert "unreachable" in row["last_error"]
    assert dispatch_once(conn, sender) == 0  # not due yet
    conn.execute("UPDATE app.outbox SET available_at = now()")
    assert dispatch_once(conn, sender) == 1
    assert len(sender.sent) == 1


def test_two_dispatchers_never_send_the_same_row(db_url, conn):
    refs = [ref() for _ in range(20)]
    for r in refs:
        submit_letter(conn, r, "Ada", "a kite please", "manual")
    sender = RecordingSender()

    def work():
        with connect(db_url, autocommit=True) as c:
            while dispatch_once(c, sender, batch=3):
                pass

    threads = [threading.Thread(target=work) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    sent = [p["case_ref"] for _, p in sender.sent]
    assert sorted(sent) == sorted(refs)
