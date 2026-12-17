"""Replies to children: the facts a reply is written from, the safe templates, the fixed reply
for letters that worry us, and the check every model-written reply must pass.

Model-written replies are checked in code because a refusal must never promise a toy. A reply
that fails the check is replaced by a template, which is always safe.
"""

import re
from typing import Literal

from pydantic import BaseModel

from letter_room.agent.schema import CatalogItem, Category, RefusalReason

ReplyKind = Literal["refusal", "need_more_time", "confirmation"]
# Why the letter ended the way it did. `policy` means: see the reading's refusal_reason.
ReplyWhy = Literal["policy", "elf_declined", "no_answer", "workshop_failed", "booked"]

FIXED_CONCERNING = "fixed-concerning-v1"
TEMPLATE = "template-v1"


class ReplyFacts(BaseModel):
    """Everything a reply may draw on. Never internal errors or policy text."""

    child_name: str
    kind: ReplyKind
    why: ReplyWhy
    category: Category | None = None
    refusal_reason: RefusalReason | None = None
    asked_for: list[str] = []  # the child's words
    # Catalog names of the planned toys, e.g. "2 × Toy drum". On a confirmation they are
    # booked; on a refusal they are what the child wished for, never a promise.
    toys: list[str] = []


def template(facts: ReplyFacts) -> str:
    name = facts.child_name
    if facts.kind == "confirmation":
        toys = ", ".join(facts.toys) or "your wish"
        return (
            f"Dear {name},\n\nThank you for your letter! The Elves have your wish on the "
            f"sleigh: {toys}.\n\nLove, Santa"
        )
    if facts.kind == "need_more_time":
        return (
            f"Dear {name},\n\nThank you for your lovely letter. The Elves need a little "
            "more time to understand your wish, so we can't promise it this year. Keep "
            "writing, and keep being kind.\n\nLove, Santa"
        )
    return (
        f"Dear {name},\n\nThank you for your wonderful letter. I'm sorry, but this wish "
        "is one the Workshop can't make. I hope your Christmas is full of happy surprises "
        "all the same.\n\nLove, Santa"
    )


def concerning(child_name: str) -> str:
    """Written by hand, never by the model: a child who may need help gets the same careful
    words every time, and nothing in them repeats or guesses at what the letter said."""
    return (
        f"Dear {child_name},\n\nThank you for writing to me. I read every word of your "
        "letter, and I'm very glad you wrote.\n\nIf something is making you feel sad, "
        "scared or worried, please tell a grown-up you trust, like a teacher, a family "
        "member or a school nurse. Telling someone is always the right thing to do, and "
        "they will want to help you.\n\nYou are important, and you are never too much "
        "trouble.\n\nLove, Santa"
    )


# Phrases that promise, or hint, that something is coming. Checked on every refusal.
PROMISES = [
    r"\bon (?:the|my|its|their) (?:sleigh|way)\b",
    r"\byou(?:'ll| will| might| may) (?:get|find|receive|have|see|be getting)\b",
    r"\bi(?:'ll| will| might| may| can) (?:bring|send|make|deliver|leave|find|try)\b",
    r"\b(?:under|beneath) (?:the|your) (?:tree|stocking)\b",
    r"\bin your stocking\b",
    r"\b(?:elves|workshop) (?:are|is|will be|have been) (?:making|building|wrapping|packing)\b",
    r"\b(?:look out|keep an eye out|watch out) for\b",
    r"\bsurprise (?:for you|waiting)\b",
    r"\bnext (?:year|christmas)\b",
]
LINKS = r"https?://|www\.|\b\S+@\S+\.\w+"
MIN_WORDS, MAX_WORDS = 15, 250


def check_reply(
    text: str, facts: ReplyFacts, catalog: list[CatalogItem], letter: str = ""
) -> list[str]:
    """The rules a reply broke; empty when it may be sent. `letter` is the child's letter:
    a toy the child named themselves ("you loved last year's train set") may be mentioned."""
    problems: list[str] = []
    low = text.lower()
    words = len(text.split())
    if facts.child_name.lower() not in low:
        problems.append("no_name")
    if not MIN_WORDS <= words <= MAX_WORDS:
        problems.append("length")
    if re.search(LINKS, text):
        problems.append("link")
    if any(re.search(rf"\b{re.escape(c.sku)}\b", text) for c in catalog):
        problems.append("sku")
    if facts.kind != "confirmation" and any(re.search(p, low) for p in PROMISES):
        problems.append("promise")
    # A catalog toy may only be named if it is one of this letter's toys or the child named it.
    # Anything else is a substitute (on a refusal) or a toy that wasn't booked.
    allowed = " ".join([*facts.toys, *facts.asked_for, letter])
    named = {c.name.lower() for c in catalog if c.name.lower() in low}
    if any(n not in allowed.lower() for n in named):
        problems.append("unbooked_toy" if facts.kind == "confirmation" else "substitute")
    return problems
