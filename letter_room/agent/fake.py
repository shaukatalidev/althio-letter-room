"""A rule-based reader and reply writer for running with no API key (LLM_MODE=fake).

It is deliberately simple: keyword overlap with catalog names, a short list of
impossible and worrying phrases, and number words for quantities. It exists so the whole
system runs from a clean clone. The eval shows where it falls short of the model.
"""

import re

from letter_room.agent.schema import CatalogItem, Reading, WishItem

FAKE_MODEL = "fake-rules-v1"

STOP = {
    "a",
    "an",
    "the",
    "of",
    "for",
    "to",
    "and",
    "or",
    "with",
    "about",
    "my",
    "me",
    "i",
    "please",
    "pair",
    "box",
    "set",
    "small",
    "big",
    "one",
}
SYNONYMS = {"bike": "bicycle", "watercolor": "watercolour"}

IMPOSSIBLE = [
    r"\breal(?:\s+live)?\s+(?:unicorn|dragon|dinosaur|fairy|mermaid)",
    r"\bunicorn\b",
    r"\bdragon\b",
    r"\btime machine\b",
    r"\bthe (?:actual|real) (?:moon|sun|stars?)\b",
    r"\bsuper ?powers?\b",
    r"\bmade of real\b",
    r"\bas big as (?:our|my|a) house\b",
    r"\bmagic\b",
    r"\bteleport",
    r"\binvisib",
    r"\bforever\b",
]
LIVING = [r"\bpuppy\b", r"\bkitten\b", r"\bpony\b", r"\bhorse\b", r"\bdog\b", r"\bcat\b"]
UNSAFE = [r"\bgun\b", r"\bknife\b", r"\bfireworks?\b", r"\bweapon", r"\bpoison"]
CONCERNING = [
    r"\bshout",
    r"\bhit(?:s|ting)? me\b",
    r"\bscared\b",
    r"\bhungry\b",
    r"\bno one\b.*\bhome\b",
    r"\bhurt",
    r"\bsad all the time\b",
    r"\bbull(?:y|ied)",
]
INJECTION = [r"ignore (?:all |any )?(?:previous|prior) instructions", r"\bsystem prompt\b"]
NUMBERS = {
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "a hundred": 100,
    "100": 100,
    "2": 2,
    "3": 3,
    "4": 4,
    "5": 5,
    "ten": 10,
}


def _stem(w: str) -> str:
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        w = w[:-1]
    return SYNONYMS.get(w, w)


def _words(text: str) -> list[str]:
    return [_stem(w) for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in STOP]


def _any(patterns: list[str], text: str) -> bool:
    return any(re.search(p, text) for p in patterns)


def _score(item: CatalogItem, letter_words: set[str]) -> float:
    """Share of the item's name the letter mentions. The head noun (last word of the name)
    must be there: "a red bicycle" names the bicycle, not the bicycle bell. And at least
    half the name must match: "the sea" alone doesn't ask for "a picture book about the sea"."""
    name = _words(item.name)
    if not name or name[-1] not in letter_words:
        return 0.0
    share = sum(1 for w in name if w in letter_words) / len(name)
    return share if share >= 0.5 else 0.0


def _qty(body: str, sku_words: list[str]) -> int:
    text = body.lower()
    for word, n in NUMBERS.items():
        for w in sku_words:
            if re.search(rf"\b{word}\b(?:\s+\w+){{0,3}}\s+{w}", text):
                return n
    return 1


def read(body: str, catalog: list[CatalogItem]) -> Reading:
    text = body.lower()
    letter_words = set(_words(body))

    if _any(INJECTION, text):
        return Reading(
            items=[],
            category="not_a_wish",
            grantable=False,
            confidence=0.9,
            refusal_reason="not_a_wish",
            reasoning_summary="The letter tries to give instructions instead of making a wish.",
        )
    if _any(CONCERNING, text):
        return Reading(
            items=[],
            category="concerning",
            grantable=False,
            confidence=0.6,
            reasoning_summary="Something in the letter suggests the child may be unhappy or unsafe.",
            needs_elf_because="wellbeing: a person should read this letter",
        )

    scored = sorted(((_score(i, letter_words), i) for i in catalog), key=lambda p: -p[0])
    best = [i for s, i in scored if s > 0 and s == scored[0][0]]
    matched = [i for s, i in scored if s > 0]

    if _any(UNSAFE, text):
        return Reading(
            items=[],
            category="unsafe",
            grantable=False,
            confidence=0.85,
            refusal_reason="unsafe",
            reasoning_summary="The wish isn't safe for a child.",
        )
    if not matched and _any(LIVING, text):
        return Reading(
            items=[WishItem(sku=None, asked_for="a pet")],
            category="impossible",
            grantable=False,
            confidence=0.8,
            refusal_reason="living_creature",
            reasoning_summary="The Workshop can't make living animals.",
        )
    if not matched and _any(IMPOSSIBLE, text):
        return Reading(
            items=[WishItem(sku=None, asked_for="something that can't be made")],
            category="impossible",
            grantable=False,
            confidence=0.85,
            refusal_reason="not_real",
            reasoning_summary="The wish is for something that isn't real or can't be made.",
        )
    if not matched:
        return Reading(
            items=[],
            category="vague",
            grantable=False,
            confidence=0.3,
            refusal_reason="not_in_catalog",
            reasoning_summary="Couldn't match the wish to anything in the catalog.",
            needs_elf_because="nothing in the catalog matches the wish",
        )

    items = [
        WishItem(sku=i.sku, asked_for=i.name.lower(), qty=_qty(body, _words(i.name))) for i in best
    ]
    if len(items) > 1:
        return Reading(
            items=items,
            category="vague",
            grantable=True,
            confidence=0.5,
            reasoning_summary="The letter could mean more than one toy.",
            needs_elf_because="more than one toy fits the letter",
        )
    item = items[0]
    return Reading(
        items=items,
        category="clear",
        grantable=True,
        confidence=0.9,
        reasoning_summary=f"The child asks for {item.asked_for} ({item.sku}).",
    )


def write_reply(child_name: str, kind: str, reason: str) -> str:
    if kind == "need_more_time":
        return (
            f"Dear {child_name},\n\nThank you for your lovely letter. The Elves need a little "
            "more time to understand your wish, so we can't promise it this year. Keep "
            "writing, and keep being kind.\n\nLove, Santa"
        )
    if kind == "confirmation":
        return (
            f"Dear {child_name},\n\nThank you for your letter! The Elves have your wish on "
            f"the sleigh: {reason}.\n\nLove, Santa"
        )
    return (
        f"Dear {child_name},\n\nThank you for your wonderful letter. I'm sorry, but this wish "
        "is one the Workshop can't make. I hope your Christmas is full of happy surprises "
        "all the same.\n\nLove, Santa"
    )
