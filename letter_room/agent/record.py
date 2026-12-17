"""Read a file of letters with Claude, outside the workflow, and show what policy would do.

    python -m letter_room.agent.record LETTERS.jsonl [--catalog CATALOG.json] [--llm record]

LETTERS.jsonl has one {"case_ref", "child" or "child_name", "body"} per line. `record`
(the default) calls Claude and saves cassettes; `replay` checks they are all there; `live`
calls Claude without saving. Cassettes go to CASSETTE_DIR (default eval/cassettes/).
With --replies it also writes the reply each letter would get (granted letters get their
confirmation; letters waiting for an Elf are skipped) and shows whether it passed the check.
"""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from letter_room.agent import claude_reader, llm, reader
from letter_room.agent.policy import Plan, decide
from letter_room.agent.replies import ReplyFacts
from letter_room.agent.schema import CatalogItem, Reading
from letter_room.settings import load_dotenv

DEMO_CATALOG = Path(__file__).resolve().parents[1] / "demo_catalog.json"
CONCURRENCY = 4


def load_catalog(path: Path) -> list[CatalogItem]:
    data = json.loads(path.read_text())
    items = data["items"] if isinstance(data, dict) else data
    return [CatalogItem(sku=i["sku"], name=i["name"]) for i in items]


def load_letters(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def reply_facts(
    letter: dict, reading: Reading, plan: Plan, names: dict[str, str]
) -> ReplyFacts | None:
    """The reply a letter gets straight after reading, as if granted letters were booked.
    None when it waits for an Elf (a worrying letter still gets its fixed reply)."""
    if plan.decision == "ask_elf" and reading.category != "concerning":
        return None
    granted = plan.decision == "grant"
    return ReplyFacts(
        child_name=letter.get("child") or letter["child_name"],
        kind="confirmation" if granted else "refusal",
        why="booked" if granted else "policy",
        category=reading.category,
        refusal_reason=reading.refusal_reason,
        asked_for=[i.asked_for for i in reading.items],
        toys=[f"{i.qty} × {names[i.sku]}" if i.qty > 1 else names[i.sku] for i in plan.items],
    )


async def run(letters: list[dict], catalog: list[CatalogItem], mode: str, replies: bool) -> int:
    skus = {c.sku for c in catalog}
    names = {c.sku: c.name for c in catalog}
    gate = asyncio.Semaphore(CONCURRENCY)
    failures = 0

    async def one(letter: dict) -> str:
        nonlocal failures
        ref = letter["case_ref"]
        async with gate:
            try:
                reading, _, key = await claude_reader.read(letter["body"], catalog, mode)
            except (llm.CassetteMiss, llm.LLMCallError, claude_reader.BadReading) as e:
                failures += 1
                return f"{ref:<14} ERROR {e}"
            plan = decide(reading, skus)
            wish = ", ".join(f"{i.qty}×{i.sku or '?'}" for i in reading.items) or "-"
            out = (
                f"{ref:<14} {plan.decision:<8} {reading.category:<13} "
                f"{reading.confidence:.2f}  {wish}  [{key[:8]}]\n{'':<15}{plan.reason}"
            )
            if not replies:
                return out
            facts = reply_facts(letter, reading, plan, names)
            if facts is None:
                return out + f"\n{'':<15}(the reply waits for an Elf)"
            reply = await reader.write_reply(facts, letter["body"], catalog)
        if reply.fallback:
            failures += 1
        status = f"FALLBACK ({reply.fallback})" if reply.fallback else "ok"
        text = reply.text.replace("\n", "\n" + " " * 17)
        return out + f"\n{'':<15}reply {reply.prompt_version}: {status}\n{'':<17}{text}\n"

    for line in await asyncio.gather(*(one(x) for x in letters)):
        print(line)
    return failures


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("letters", type=Path)
    ap.add_argument("--catalog", type=Path, default=DEMO_CATALOG)
    ap.add_argument("--llm", default="record", choices=("live", "record", "replay"))
    ap.add_argument("--replies", action="store_true", help="also write each reply")
    args = ap.parse_args(argv)
    os.environ["LLM_MODE"] = args.llm
    catalog = load_catalog(args.catalog)
    letters = load_letters(args.letters)
    print(
        f"{len(letters)} letters, {len(catalog)} catalog items, model {claude_reader.model_name()}"
        f", prompt {claude_reader.prompt_version()}, LLM_MODE={args.llm}, cassettes in "
        f"{llm.cassette_dir()}\n"
    )
    failures = asyncio.run(run(letters, catalog, args.llm, args.replies))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
