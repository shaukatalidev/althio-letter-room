"""Run the flag pack through the whole system and print the flag.

    python scripts/run_pack.py --pack flag_pack/ --logs run_logs/

Needs `docker compose up -d` and HATCHET_CLIENT_TOKEN in .env. It uses its own database
(`letterroom_pack` by default) and a fresh Hatchet namespace, so it never touches the data
you use by hand, and running it twice never meets an earlier run's letters.

Letters are read from cassettes in <pack>/cassettes/ (`--llm replay`, no API key). Record
them once with `--llm record`. They stay next to the pack, outside the public repo.
"""

import argparse
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from letter_room.settings import load_dotenv

load_dotenv(ROOT / ".env")
# Must be set before anything builds the Hatchet client.
os.environ["HATCHET_CLIENT_NAMESPACE"] = f"pack_{int(time.time())}"

from letter_room.agent import claude_reader, llm
from letter_room.agent.schema import CatalogItem
from letter_room.db.conn import database_url
from letter_room.pack import Pack, ensure_database, run_pack


def missing_cassettes(pack: Pack) -> list[str]:
    catalog = [CatalogItem(sku=i["sku"], name=i["name"]) for i in pack.catalog]
    missing = []
    for letter in pack.letters:
        key = llm.request_key(claude_reader.build_request(letter["body"], catalog))
        if not (llm.cassette_dir() / f"{key}.json").exists():
            missing.append(letter["case_ref"])
    return missing


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--pack", type=Path, default=ROOT / "flag_pack")
    ap.add_argument("--logs", type=Path, default=ROOT / "run_logs")
    ap.add_argument("--db", default="letterroom_pack", help="database name to run in")
    ap.add_argument("--llm", default="replay", choices=("fake", "live", "record", "replay"))
    ap.add_argument("--timeout", type=float, default=900, help="seconds to wait for letters")
    args = ap.parse_args()
    if not os.environ.get("HATCHET_CLIENT_TOKEN"):
        print("HATCHET_CLIENT_TOKEN is not set (.env).")
        return 1

    pack = Pack.load(args.pack)
    os.environ["CASSETTE_DIR"] = str((args.pack / "cassettes").resolve())
    if args.llm == "replay" and (missing := missing_cassettes(pack)):
        print(f"No cassette for {len(missing)} letters in {os.environ['CASSETTE_DIR']}.")
        print("Record them once with --llm record (needs ANTHROPIC_API_KEY).")
        return 1
    db_url = ensure_database(database_url(), args.db)
    process_logs = ROOT / ".devstack" / os.environ["HATCHET_CLIENT_NAMESPACE"]
    print(f"Pack {pack.pack_id}: {len(pack.letters)} letters, {len(pack.faults)} faults")
    print(
        f"LLM_MODE={args.llm}. Database {args.db}, Hatchet namespace {os.environ['HATCHET_CLIENT_NAMESPACE']}"
    )
    if args.llm != "fake":
        print(f"Cassettes in {os.environ['CASSETTE_DIR']}")
    print(f"Process logs in {process_logs}\n")

    r = run_pack(
        pack,
        args.logs,
        db_url,
        process_logs,
        timeout_s=args.timeout,
        stack_kwargs={"llm_mode": args.llm},
    )

    booked = sum(1 for o in r.outcomes.values() if o == "booked")
    print(f"\nFinished in {r.seconds:.0f}s: {booked} booked, {len(r.outcomes) - booked} refused")
    print(f"Approvals given: {r.approvals_given}. Worker deaths (restarted): {r.worker_deaths}")
    if r.unfinished:
        print(f"NOT FINISHED: {', '.join(r.unfinished)}")
    if r.faults_not_fired:
        print(f"FAULTS NOT FIRED: {', '.join(r.faults_not_fired)}")
    print(f"Replies: {r.replies}")
    print(f"Logs in {args.logs}: {r.log_counts}\n")
    print(r.digest_output or "(no digest.py in the pack)")
    ok = (r.flag or not pack.digest) and not r.unfinished and not r.faults_not_fired
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
