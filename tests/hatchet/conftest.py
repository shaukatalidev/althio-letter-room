"""Real Hatchet + simulator processes + worker subprocesses, in a throwaway Hatchet namespace.

These tests need `docker compose up -d` (Postgres + hatchet-lite) and a HATCHET_CLIENT_TOKEN
(in the environment or .env). They are skipped otherwise.
"""

import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx
import pytest

from letter_room.db.conn import connect
from letter_room.devstack import free_port as _free_port
from letter_room.devstack import wait_http as _wait_http
from letter_room.letters import seed_catalog, store_letter
from letter_room.settings import load_dotenv
from tests.conftest import fresh_database

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")

# Must be set before anything imports letter_room.workflows.client (it builds the Hatchet client).
NAMESPACE = f"test_{uuid.uuid4().hex[:8]}"
os.environ["HATCHET_CLIENT_NAMESPACE"] = NAMESPACE


CLIENT_TIMEOUT_S = "2"  # worker's client timeouts in these tests
SIM_HANG_S = "4"  # longer than the client timeout
# Seconds, not hours: remind, escalate, then expire.
APPROVAL_LADDER = {
    "APPROVAL_REMIND_AFTER_S": "3",
    "APPROVAL_ESCALATE_AFTER_S": "6",
    "APPROVAL_DEADLINE_S": "9",
}


@pytest.fixture(scope="session")
def db_url():
    """Not the session database the unit and integration tests share: their catalog rows
    (several kites) would turn the kite letters here into questions for an Elf."""
    with fresh_database() as url:
        yield url


@pytest.fixture(scope="session")
def hatchet_ready():
    if not os.environ.get("HATCHET_CLIENT_TOKEN"):
        pytest.skip("HATCHET_CLIENT_TOKEN not set")
    try:
        httpx.get("http://localhost:8888/api/ready", timeout=2).raise_for_status()
    except httpx.HTTPError as e:
        pytest.skip(f"hatchet-lite not reachable ({e}). Run `docker compose up -d`.")


@pytest.fixture(scope="session")
def sim_urls(db_url, tmp_path_factory):
    logs = tmp_path_factory.mktemp("sims")
    procs, urls = [], {}
    for service in ("stockroom", "workshop", "sleigh"):
        port = _free_port()
        env = {
            **os.environ,
            "SERVICE": service,
            "DATABASE_URL": db_url,
            "SIM_HANG_S": SIM_HANG_S,
            "SIM_SLOW_S": "0.5",
        }
        procs.append(
            subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "letter_room.sims.app:app",
                    "--port",
                    str(port),
                    "--log-level",
                    "warning",
                ],
                cwd=ROOT,
                env=env,
                stdout=(logs / f"{service}.log").open("w"),
                stderr=subprocess.STDOUT,
            )
        )
        urls[service] = f"http://127.0.0.1:{port}"
    for url in urls.values():
        _wait_http(url + "/healthz")
    yield urls
    for p in procs:
        p.kill()


class WorkerHarness:
    """Starts the letter worker as a subprocess and restarts it when it dies."""

    def __init__(self, db_url: str, sim_urls: dict, log_dir: Path) -> None:
        self.env = {
            **os.environ,
            "DATABASE_URL": db_url,
            "WORKER_NAME": f"{NAMESPACE}-worker",
            **{f"{s.upper()}_URL": u for s, u in sim_urls.items()},
            **{f"SIM_TIMEOUT_{s.upper()}_S": CLIENT_TIMEOUT_S for s in sim_urls},
            "LLM_MODE": "fake",
            **APPROVAL_LADDER,
            # Absent unless a crash test arms a failpoint (letter_room/failpoints.py).
            "FAILPOINT_FILE": str(log_dir / "failpoint"),
        }
        self.failpoint_file = log_dir / "failpoint"
        self.log_dir = log_dir
        self.proc: subprocess.Popen | None = None
        self.starts = 0

    def start(self) -> None:
        self.starts += 1
        log = self.log_dir / f"worker-{self.starts}.log"
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "letter_room.workflows.worker"],
            cwd=ROOT,
            env=self.env,
            stdout=log.open("w"),
            stderr=subprocess.STDOUT,
        )
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if "waiting for tasks" in log.read_text():
                return
            if self.proc.poll() is not None:
                raise RuntimeError(f"worker exited during startup:\n{log.read_text()[-2000:]}")
            time.sleep(0.2)
        raise RuntimeError(f"worker did not start:\n{log.read_text()[-2000:]}")

    def wait_for_death(self, timeout: float = 60) -> int:
        return self.proc.wait(timeout=timeout)

    def arm_failpoint(self, name: str) -> None:
        from letter_room.failpoints import arm

        arm(self.failpoint_file, name)

    def disarm_failpoint(self) -> None:
        self.failpoint_file.unlink(missing_ok=True)

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()


@pytest.fixture(scope="session")
def dispatcher(hatchet_ready, db_url):
    """Sends outbox rows (letter triggers, Elf decisions) to Hatchet, as the API will."""
    from letter_room.outbox import Dispatcher

    d = Dispatcher(db_url, every_s=0.2).start()
    yield d
    d.stop()


@pytest.fixture(scope="session")
def worker(hatchet_ready, dispatcher, db_url, sim_urls, tmp_path_factory):
    harness = WorkerHarness(db_url, sim_urls, tmp_path_factory.mktemp("worker"))
    harness.start()
    yield harness
    harness.stop()


CATALOG = [
    {"sku": "LTR-KITE", "name": "Blue kite", "stock": 10},
    {"sku": "LTR-DRUM", "name": "Toy drum", "stock": 10},
]


@pytest.fixture
def new_letter(db_url, sim_urls):
    for url in sim_urls.values():
        httpx.post(url + "/admin/reset", json={"catalog": CATALOG, "faults": []}).raise_for_status()
    with connect(db_url, autocommit=True) as conn:
        seed_catalog(conn, CATALOG)

    def make(body, child="Test"):
        ref = f"NP-L{uuid.uuid4().hex[:6].upper()}"
        with connect(db_url, autocommit=True) as conn:
            store_letter(conn, ref, child, body, "manual")
        return ref

    return make
