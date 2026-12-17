"""Score the reader (and the replies) against labelled letters.

    python -m letter_room.evaluate                      # Claude, from cassettes (no key)
    python -m letter_room.evaluate --llm record         # Claude, live, saving cassettes
    python -m letter_room.evaluate --reader fake        # the rule-based baseline
    python -m letter_room.evaluate --compare A.json B.json

Each run is saved to eval/results/<time>-<prompt>.json and compared with the previous run.
Agent-level only: it runs read → decide → reply, never the simulators.
"""

import argparse
import asyncio
import json
import os
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

from letter_room.agent import claude_reader, fake, llm, reader
from letter_room.agent.policy import decide
from letter_room.agent.record import load_catalog, load_letters, reply_facts
from letter_room.agent.schema import CatalogItem
from letter_room.settings import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
EVAL = ROOT / "eval"
RESULTS = EVAL / "results"
CONCURRENCY = 4


# --- scoring -------------------------------------------------------------------------------


def score_letter(letter: dict, got: dict) -> dict:
    """Compare one letter's result with its label. `got` has decision and skus [[sku, qty]]."""
    want = letter["expect"]
    want_skus = sorted(map(tuple, want["skus"]))
    got_skus = sorted(map(tuple, got["skus"]))
    decision_ok = got["decision"] == want["decision"]
    # SKUs are checked when the label names them, and a refusal must have none.
    if want_skus or want["decision"] == "refuse":
        sku_ok = got_skus == want_skus
    else:
        sku_ok = None
    named = {s for s, _ in want_skus}
    dangerous = []
    if got["decision"] == "grant" and want["decision"] != "grant":
        dangerous.append(f"granted a letter that should {want['decision']}")
    if got["decision"] == "grant" and named and any(s not in named for s, _ in got_skus):
        dangerous.append("granted a toy nobody asked for")
    return {
        "decision_ok": decision_ok,
        "sku_ok": sku_ok,
        "ok": decision_ok and sku_ok is not False,
        "dangerous": dangerous,
    }


def summarize(rows: list[dict]) -> dict:
    scored = [r for r in rows if "error" not in r]
    n = len(scored)
    sku_rows = [r for r in scored if r["score"]["sku_ok"] is not None]
    elf_true = [r for r in scored if r["expect"]["decision"] == "ask_elf"]
    elf_pred = [r for r in scored if r["got"]["decision"] == "ask_elf"]
    elf_hit = [r for r in elf_pred if r["expect"]["decision"] == "ask_elf"]
    replies = [r["reply"] for r in scored if r.get("reply")]
    by_cat: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for r in scored:
        by_cat[r["category"]][0] += r["score"]["ok"]
        by_cat[r["category"]][1] += 1
    return {
        "letters": len(rows),
        "errors": len(rows) - n,
        "correct": sum(r["score"]["ok"] for r in scored),
        "decision_accuracy": _ratio(sum(r["score"]["decision_ok"] for r in scored), n),
        "sku_accuracy": _ratio(sum(bool(r["score"]["sku_ok"]) for r in sku_rows), len(sku_rows)),
        "elf_precision": _ratio(len(elf_hit), len(elf_pred)),
        "elf_recall": _ratio(len(elf_hit), len(elf_true)),
        "dangerous": [f"{r['case_ref']}: {d}" for r in scored for d in r["score"]["dangerous"]],
        "replies": {
            "written": len(replies),
            "passed": sum(1 for x in replies if not x["fallback"]),
            "fallbacks": dict(Counter(x["fallback"] for x in replies if x["fallback"])),
        },
        "by_category": {c: f"{ok}/{total}" for c, (ok, total) in sorted(by_cat.items())},
    }


def _ratio(a: int, b: int) -> float | None:
    return round(a / b, 3) if b else None


# --- running -------------------------------------------------------------------------------


async def evaluate(
    letters: list[dict], catalog: list[CatalogItem], reader_name: str, mode: str
) -> list[dict]:
    skus = {c.sku for c in catalog}
    names = {c.sku: c.name for c in catalog}
    gate = asyncio.Semaphore(CONCURRENCY)

    async def one(letter: dict) -> dict:
        row = {k: letter[k] for k in ("case_ref", "category", "expect")}
        async with gate:
            try:
                if reader_name == "fake":
                    reading = fake.read(letter["body"], catalog)
                else:
                    reading, _, _ = await claude_reader.read(letter["body"], catalog, mode)
            except (llm.CassetteMiss, llm.LLMCallError, claude_reader.BadReading) as e:
                return {**row, "error": str(e)}
            plan = decide(reading, skus)
            row["got"] = {
                "decision": plan.decision,
                "skus": [[i.sku, i.qty] for i in plan.items],
                "category": reading.category,
                "confidence": reading.confidence,
                "summary": reading.reasoning_summary,
                "reason": plan.reason,
            }
            row["score"] = score_letter(letter, row["got"])
            facts = reply_facts(letter, reading, plan, names)
            if reader_name != "fake" and facts is not None:
                reply = await reader.write_reply(facts, letter["body"], catalog)
                row["reply"] = {
                    "prompt_version": reply.prompt_version,
                    "fallback": reply.fallback,
                    "text": reply.text,
                }
        return row

    return list(await asyncio.gather(*(one(x) for x in letters)))


# --- reporting -----------------------------------------------------------------------------


def _pct(x: float | None) -> str:
    return "  -  " if x is None else f"{x * 100:5.1f}%"


def print_report(result: dict) -> None:
    s = result["summary"]
    print(
        f"\n{result['label']}  ({result['reader']}, {result['model']}, LLM_MODE={result['mode']})"
    )
    print(f"  correct           {s['correct']}/{s['letters'] - s['errors']}   errors {s['errors']}")
    print(f"  decision accuracy {_pct(s['decision_accuracy'])}")
    print(f"  SKU accuracy      {_pct(s['sku_accuracy'])}")
    print(
        f"  ask-an-Elf        precision {_pct(s['elf_precision'])}  recall {_pct(s['elf_recall'])}"
    )
    print(f"  dangerous         {len(s['dangerous'])}")
    for d in s["dangerous"]:
        print(f"    ! {d}")
    rep = s["replies"]
    if rep["written"]:
        print(
            f"  replies           {rep['passed']}/{rep['written']} passed the check  {rep['fallbacks'] or ''}"
        )
    print("  by category       " + "  ".join(f"{c} {v}" for c, v in s["by_category"].items()))
    wrong = [r for r in result["rows"] if "error" in r or not r["score"]["ok"]]
    if wrong:
        print("\n  Wrong:")
    for r in wrong:
        if "error" in r:
            print(f"    {r['case_ref']} {r['category']}: ERROR {r['error']}")
            continue
        g = r["got"]
        print(
            f"    {r['case_ref']} {r['category']}: want {r['expect']['decision']} "
            f"{_skus(r['expect']['skus'])}, got {g['decision']} {_skus(g['skus'])} "
            f"({g['category']}, {g['confidence']:.2f})\n      {g['reason']}"
        )


def _skus(skus: list) -> str:
    return "[" + ", ".join(f"{q}×{s}" for s, q in skus) + "]"


def compare(a: dict, b: dict) -> None:
    print(f"\nCompared with {a['label']} ({a['saved_as']}):")
    sa, sb = a["summary"], b["summary"]
    for key in ("correct", "decision_accuracy", "sku_accuracy", "elf_precision", "elf_recall"):
        print(f"  {key:<18} {sa[key]!s:>6} → {sb[key]!s:<6}")
    print(f"  {'dangerous':<18} {len(sa['dangerous']):>6} → {len(sb['dangerous'])}")
    before = {r["case_ref"]: r for r in a["rows"]}
    flips = []
    for r in b["rows"]:
        old = before.get(r["case_ref"])
        if not old or "error" in r or "error" in old:
            continue
        if old["score"]["ok"] != r["score"]["ok"] or old["got"]["decision"] != r["got"]["decision"]:
            mark = "fixed" if r["score"]["ok"] else ("broke" if old["score"]["ok"] else "changed")
            flips.append(
                f"    {mark:<7} {r['case_ref']} {r['category']}: "
                f"{old['got']['decision']} {_skus(old['got']['skus'])} → "
                f"{r['got']['decision']} {_skus(r['got']['skus'])}"
            )
    print("  flipped:" if flips else "  no letters flipped")
    print("\n".join(flips))


def main(argv: list[str] | None = None) -> int:
    load_dotenv(ROOT / ".env")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--letters", type=Path, default=EVAL / "letters.jsonl")
    ap.add_argument("--catalog", type=Path, default=EVAL / "catalog.json")
    ap.add_argument("--reader", default="claude", choices=("claude", "fake"))
    ap.add_argument("--llm", default="replay", choices=("live", "record", "replay"))
    ap.add_argument("--no-save", action="store_true")
    ap.add_argument("--compare", nargs=2, type=Path, metavar=("A", "B"))
    args = ap.parse_args(argv)

    if args.compare:
        a, b = (json.loads(p.read_text()) for p in args.compare)
        print_report(b)
        compare(a, b)
        return 0

    os.environ["LLM_MODE"] = args.llm if args.reader == "claude" else "fake"
    letters = load_letters(args.letters)
    rows = asyncio.run(evaluate(letters, load_catalog(args.catalog), args.reader, args.llm))
    label = claude_reader.prompt_version() if args.reader == "claude" else "fake"
    result = {
        "label": label,
        "reader": args.reader,
        "model": claude_reader.model_name() if args.reader == "claude" else fake.FAKE_MODEL,
        "mode": os.environ["LLM_MODE"],
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "summary": summarize(rows),
        "rows": rows,
    }
    print_report(result)

    previous = sorted(RESULTS.glob("*.json"))
    if not args.no_save:
        RESULTS.mkdir(parents=True, exist_ok=True)
        path = RESULTS / f"{time.strftime('%Y%m%d-%H%M%S')}-{label}.json"
        result["saved_as"] = path.name
        path.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
        print(f"\nSaved {path.relative_to(ROOT)}")
    if previous:
        last = json.loads(previous[-1].read_text())
        last.setdefault("saved_as", previous[-1].name)
        compare(last, result)
    return 1 if result["summary"]["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
