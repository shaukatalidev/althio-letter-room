"""Run the whole system on this machine: three simulators, two supervised letter workers,
the outbox dispatcher and the desk API; with --web, the desk's web server too. Postgres and
hatchet-lite come from `docker compose up -d`. `make up` does all of it.

    python -m letter_room.devstack [--web] [--llm live]

The pack runner and the Hatchet tests start the same processes through `Stack`. A worker
that dies (the `kill_worker_after_commit` fault SIGKILLs it) is started again, as an
orchestrator would. Its unfinished work moves to the other worker in the meantime.
"""

import json
import logging
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Self
from urllib.parse import urlparse

import httpx

from letter_room.sims.config import SERVICES

ROOT = Path(__file__).resolve().parents[1]
DEMO_CATALOG = ROOT / "letter_room" / "demo_catalog.json"
WEB = ROOT / "web"
WEB_PORT = 5173
log = logging.getLogger("letter_room.devstack")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def busy(port: int) -> bool:
    for host in ("127.0.0.1", "::1"):
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return True
        except OSError:
            pass
    return False


def wait_http(url: str, timeout: float = 20) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if httpx.get(url, timeout=1).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.2)
    raise RuntimeError(f"{url} never became healthy")


class SupervisedWorker:
    """One letter worker process, started again whenever it exits until stop() is called."""

    def __init__(self, name: str, env: dict, log_dir: Path) -> None:
        self.name = name
        self.env = {**env, "WORKER_NAME": name}
        self.log_dir = log_dir
        self.proc: subprocess.Popen | None = None
        self.starts = 0
        self.deaths: list[int] = []  # exit codes, newest last
        self._stopping = threading.Event()
        self._thread: threading.Thread | None = None

    def _spawn(self) -> None:
        self.starts += 1
        logfile = self.log_dir / f"{self.name}-{self.starts}.log"
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "letter_room.workflows.worker"],
            cwd=ROOT,
            env=self.env,
            stdout=logfile.open("w"),
            stderr=subprocess.STDOUT,
            start_new_session=True,  # Ctrl-C reaches only us; stop() ends it
        )
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if "waiting for tasks" in logfile.read_text():
                return
            if self.proc.poll() is not None:
                raise RuntimeError(f"{self.name} exited during startup:\n{logfile.read_text()}")
            time.sleep(0.2)
        raise RuntimeError(f"{self.name} did not start:\n{logfile.read_text()[-2000:]}")

    def _supervise(self) -> None:
        while not self._stopping.is_set():
            code = self.proc.wait()
            if self._stopping.is_set():
                return
            self.deaths.append(code)
            log.warning("%s died (exit %s), starting it again", self.name, code)
            time.sleep(1)
            try:
                self._spawn()
            except RuntimeError:
                log.exception("%s failed to restart", self.name)
                time.sleep(5)

    def start(self) -> None:
        self._spawn()
        self._thread = threading.Thread(target=self._supervise, name=self.name, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stopping.set()
        if self.proc and self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()


class Stack:
    def __init__(
        self,
        db_url: str,
        log_dir: Path,
        *,
        sim_ports: dict[str, int] | None = None,
        workers: int = 2,
        llm_mode: str = "fake",
        sim_env: dict | None = None,
        worker_env: dict | None = None,
    ) -> None:
        self.db_url = db_url
        self.log_dir = Path(log_dir)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        ports = sim_ports or {s: free_port() for s in SERVICES}
        self.sim_urls = {s: f"http://127.0.0.1:{ports[s]}" for s in SERVICES}
        self.sim_env = sim_env or {}
        self.worker_env = {
            **os.environ,
            "DATABASE_URL": db_url,
            **{f"{s.upper()}_URL": u for s, u in self.sim_urls.items()},
            "LLM_MODE": llm_mode,
            **(worker_env or {}),
        }
        self.sims: list[subprocess.Popen] = []
        self.workers = [
            SupervisedWorker(f"letter-worker-{i + 1}", self.worker_env, self.log_dir)
            for i in range(workers)
        ]

    def start(self) -> "Stack":
        for service, url in self.sim_urls.items():
            port = str(urlparse(url).port)
            self.sims.append(
                subprocess.Popen(
                    [sys.executable, "-m", "uvicorn", "letter_room.sims.app:app"]
                    + ["--port", port, "--log-level", "warning"],
                    cwd=ROOT,
                    env={**os.environ, "SERVICE": service, "DATABASE_URL": self.db_url}
                    | self.sim_env,
                    stdout=(self.log_dir / f"{service}.log").open("w"),
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            )
        for url in self.sim_urls.values():
            wait_http(url + "/healthz")
        for w in self.workers:
            w.start()
        return self

    def reset_sims(self, catalog: list[dict], faults: list[dict]) -> None:
        for url in self.sim_urls.values():
            httpx.post(
                url + "/admin/reset", json={"catalog": catalog, "faults": faults}, timeout=10
            ).raise_for_status()

    def worker_deaths(self) -> int:
        return sum(len(w.deaths) for w in self.workers)

    def stop(self) -> None:
        for w in self.workers:
            w.stop()
        for p in self.sims:
            p.terminate()
        for p in self.sims:
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()

    def __enter__(self) -> Self:
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()


def main(argv: list[str] | None = None) -> int:
    import argparse

    from letter_room.admin import reset_app
    from letter_room.db.conn import connect, database_url
    from letter_room.db.migrate import migrate
    from letter_room.outbox import Dispatcher
    from letter_room.settings import load_dotenv

    ap = argparse.ArgumentParser(description=__doc__)
    # fake until the model reader lands; then replay (cassettes, no key) becomes the default
    ap.add_argument("--llm", default="fake", choices=("fake", "live", "record", "replay"))
    ap.add_argument("--web", action="store_true", help="also serve the desk on :5173")
    args = ap.parse_args(argv)
    load_dotenv(ROOT / ".env")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    if not os.environ.get("HATCHET_CLIENT_TOKEN"):
        print("HATCHET_CLIENT_TOKEN is not set (.env). See README: Running locally.")
        return 1
    ports = {
        s: urlparse(os.environ.get(f"{s.upper()}_URL", f"http://localhost:{p}")).port
        for s, p in zip(SERVICES, (8101, 8102, 8103), strict=True)
    }
    api_port = int(os.environ.get("API_PORT", "8000"))
    taken = [p for p in [*ports.values(), api_port] + ([WEB_PORT] if args.web else []) if busy(p)]
    if taken:
        print(f"Port {', '.join(map(str, taken))} already in use. Is the stack already running?")
        return 1
    if args.web and not (WEB / "node_modules" / ".bin" / "vite").exists():
        print("The desk isn't installed: cd web && npm ci")
        return 1
    db_url = database_url()
    migrate(db_url)
    log_dir = ROOT / ".devstack" / "logs"
    stack = Stack(db_url, log_dir, sim_ports=ports, llm_mode=args.llm)
    stack.start()
    # A fresh database has no toys, and nothing can be granted from an empty catalog. The
    # Stockroom's inventory is checked too: a reset that stopped halfway leaves it empty.
    with connect(db_url) as conn:
        no_catalog = any(
            conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() is None
            for table in ("app.catalog", "sim.inventory")
        )
    if no_catalog:
        catalog = json.loads(DEMO_CATALOG.read_text())["items"]
        with connect(db_url) as conn:
            reset_app(conn, catalog)
        stack.reset_sims(catalog, [])
        log.info("the catalog or the stockroom was empty; loaded the demo catalog")
    dispatcher = Dispatcher(db_url).start()
    api = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "letter_room.api.app:app"]
        + ["--port", str(api_port), "--log-level", "warning"],
        cwd=ROOT,
        env={**stack.worker_env, "DATABASE_URL": db_url},
        stdout=(log_dir / "api.log").open("w"),
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    wait_http(f"http://127.0.0.1:{api_port}/api/health")
    web = None
    if args.web:
        web = subprocess.Popen(
            [str(WEB / "node_modules" / ".bin" / "vite"), "--port", str(WEB_PORT), "--strictPort"],
            cwd=WEB,
            env={**os.environ, "DESK_API": f"http://127.0.0.1:{api_port}"},
            stdout=(log_dir / "web.log").open("w"),
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        wait_http(f"http://localhost:{WEB_PORT}/")
    desk = f"http://localhost:{WEB_PORT}" if web else "cd web && npm run dev"
    print(
        "\nThe Letter Room is running.\n"
        f"  desk      {desk}\n"
        + "".join(f"  {s:<9} {u}\n" for s, u in stack.sim_urls.items())
        + f"  workers   {len(stack.workers)} (restarted if they die), LLM_MODE={args.llm}\n"
        f"  desk API  http://localhost:{api_port}/api\n"
        f"  logs      {log_dir}\n"
        "  Hatchet   http://localhost:8888\n\n"
        "Try: python -m letter_room.cli submit --child Ada 'Please may I have a blue kite'\n"
        "Stop with Ctrl-C.\n",
        flush=True,
    )
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    print("stopping…")
    if web:
        web.terminate()
    api.terminate()
    dispatcher.stop()
    stack.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
