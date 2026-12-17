"""scripts/run_pack.py end to end on a small pack written here (never the private one):
its own database, Hatchet namespace, simulators and two supervised workers, with every
fault type scheduled, including one that kills a worker."""

import json
import subprocess
import sys
import uuid
from collections import defaultdict

import psycopg
import pytest

from letter_room.db.conn import database_url

from .conftest import ROOT

pytestmark = [pytest.mark.hatchet, pytest.mark.crash]

CATALOG = {
    "pack_id": "mini",
    "items": [
        {"sku": "MINI-KITE", "name": "Blue kite", "stock": 10},
        {"sku": "MINI-DRUM", "name": "Toy drum", "stock": 10},
        {"sku": "MINI-ROBOT", "name": "Wind-up robot", "stock": 10},
    ],
}
LETTERS = [
    {"case_ref": "MP-1", "child": "Ada", "body": "Dear Santa, a blue kite please!"},
    {"case_ref": "MP-2", "child": "Ben", "body": "I would love a wind-up robot."},
    {"case_ref": "MP-3", "child": "Cy", "body": "Could I have a real unicorn that flies?"},
    {"case_ref": "MP-4", "child": "Di", "body": "Two toy drums please, one for my sister."},
    {"case_ref": "MP-5", "child": "Ed", "body": "A toy drum for me please."},
]
FAULTS = [
    {"id": "m1", "service": "stockroom", "call": 1, "fault": "lose_response_after_commit"},
    {"id": "m2", "service": "stockroom", "call": 3, "fault": "timeout"},
    {"id": "m3", "service": "workshop", "call": 2, "fault": "kill_worker_after_commit"},
    {"id": "m4", "service": "workshop", "call": 4, "fault": "error"},
    {"id": "m5", "service": "workshop", "call": 5, "fault": "slow"},
    {"id": "m6", "service": "sleigh", "call": 2, "fault": "rate_limit"},
]
EXPECTED = {
    "MP-1": "booked",
    "MP-2": "booked",
    "MP-3": "refused",
    "MP-4": "booked",
    "MP-5": "booked",
}


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def test_run_pack_finishes_every_letter_and_fires_every_fault(hatchet_ready, tmp_path):
    pack, logs = tmp_path / "pack", tmp_path / "logs"
    pack.mkdir()
    (pack / "catalog.json").write_text(json.dumps(CATALOG))
    (pack / "fault_schedule.json").write_text(json.dumps({"pack_id": "mini", "faults": FAULTS}))
    (pack / "flag_letters.jsonl").write_text("".join(json.dumps(x) + "\n" for x in LETTERS))
    db_name = f"letterroom_packtest_{uuid.uuid4().hex[:6]}"
    try:
        out = subprocess.run(
            [sys.executable, "scripts/run_pack.py", "--pack", str(pack), "--logs", str(logs)]
            + ["--db", db_name, "--timeout", "300", "--llm", "fake"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=420,
            check=False,
        )
        assert out.returncode == 0, out.stdout + out.stderr
        assert "Worker deaths (restarted): 1" in out.stdout

        outcomes = {r["case_ref"]: r["outcome"] for r in read_jsonl(logs / "outcomes.jsonl")}
        assert outcomes == EXPECTED
        assert sorted(r["id"] for r in read_jsonl(logs / "faults.jsonl")) == [
            f["id"] for f in FAULTS
        ]

        signs = {"reserve": 1, "build": 1, "book": 1, "release": -1, "cancel": -1}
        net = defaultdict(lambda: [0, 0, 0])
        for i, service in enumerate(("stockroom", "workshop", "sleigh")):
            for e in read_jsonl(logs / f"{service}.jsonl"):
                net[e["case_ref"]][i] += signs[e["op"]] * e["qty"]
        assert dict(net) == {
            "MP-1": [1, 1, 1],
            "MP-2": [1, 1, 1],
            "MP-4": [2, 2, 2],
            "MP-5": [1, 1, 1],
        }
    finally:
        with psycopg.connect(database_url(), autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)')
