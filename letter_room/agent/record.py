"""Read a file of letters with Claude, outside the workflow, and show what policy would do.

    python -m letter_room.agent.record LETTERS.jsonl [--catalog CATALOG.json] [--llm record]

LETTERS.jsonl has one {"case_ref", "child" or "child_name", "body"} per line. `record`
(the default) calls Claude and saves cassettes; `replay` checks they are all there; `live`
calls Claude without saving. Cassettes go to CASSETTE_DIR (default eval/cassettes/).
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

from letter_room.agent import claude_reader, llm
from letter_room.agent.policy import decide
from letter_room.agent.schema import CatalogItem
from letter_room.settings import load_dotenv

DEMO_CATALOG = Path(__file__).resolve().parents[1] / "demo_catalog.json"
CONCURRENCY = 4


def load_catalog(path: Path) -> list[CatalogItem]:
    data = json.loads(path.read_text())
    items = data["items"] if isinstance(data, dict) else data
    return [CatalogItem(sku=i["sku"], name=i["name"]) for i in items]


def load_letters(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


async def run(letters: list[dict], catalog: list[CatalogItem], mode: str) -> int:
    skus = {c.sku for c in catalog}
    gate = asyncio.Semaphore(CONCURRENCY)
    failures = 0

    async def one(letter: dict) -> None:
        nonlocal failures
        async with gate:
            try:
                reading, _, key = await claude_reader.read(letter["body"], catalog, mode)
            except (llm.CassetteMiss, llm.LLMCallError, claude_reader.BadReading) as e:
                failures += 1
                print(f"{letter['case_ref']:<14} ERROR {e}")
                return
        plan = decide(reading, skus)
        wish = ", ".join(f"{i.qty}×{i.sku or '?'}" for i in reading.items) or "-"
        print(
            f"{letter['case_ref']:<14} {plan.decision:<8} {reading.category:<13} "
            f"{reading.confidence:.2f}  {wish}  [{key[:8]}]\n{'':<15}{plan.reason}"
        )

    await asyncio.gather(*(one(x) for x in letters))
    return failures


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("letters", type=Path)
    ap.add_argument("--catalog", type=Path, default=DEMO_CATALOG)
    ap.add_argument("--llm", default="record", choices=("live", "record", "replay"))
    args = ap.parse_args(argv)
    catalog = load_catalog(args.catalog)
    letters = load_letters(args.letters)
    print(
        f"{len(letters)} letters, {len(catalog)} catalog items, model {claude_reader.model_name()}"
        f", prompt {claude_reader.PROMPT_VERSION}, LLM_MODE={args.llm}, cassettes in "
        f"{llm.cassette_dir()}\n"
    )
    failures = asyncio.run(run(letters, catalog, args.llm))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
