"""Words for an Elf. Every status line the desk shows is made here, so the glossary lives in
one place and the web app never has to turn `rate_limited` into English.
"""

import os
from datetime import UTC, datetime

# Same default as letter_room/workflows/tools.py; read here so the API needs no Hatchet client.
RETRIES = int(os.environ.get("TOOL_RETRIES", "12"))

SERVICE = {"stockroom": "the Stockroom", "workshop": "the Workshop", "sleigh": "the Sleigh"}
OP = {
    "reserve": "putting one aside",
    "build": "making it",
    "book": "booking a sleigh seat",
    "release": "putting it back",
    "cancel": "cancelling",
}
MAX_ATTEMPTS = RETRIES + 1
SLOW_AFTER_S = 5

STATUS = {
    "received": "Just arrived",
    "reading": "Reading the letter",
    "awaiting_elf": "Waiting for an Elf",
    "granting": "Making the toy",
    "booked": "Booked: on the sleigh",
    "refused": "Kindly refused",
    "stuck": "Stuck: needs an Elf to look",
}

CALL_STATE = {
    "in_flight": "Asking",
    "ok": "Done",
    "replayed": "Already done (answered from its record, not done twice)",
    "error": "Something went wrong there",
    "timeout": "No answer in time",
    "rate_limited": "Too busy, asked us to wait",
    "lost_response": "Done, but the answer got lost on the way",
    "abandoned": "A worker stopped mid-call; another one picked it up",
    "rejected": "Said no for good",
}

CATEGORY = {
    "clear": "A clear wish",
    "vague": "Not sure what they want",
    "contradictory": "The letter says two different things",
    "impossible": "Something we can't make",
    "unsafe": "Something that isn't safe",
    "concerning": "Something worrying in the letter",
    "not_a_wish": "Not a wish",
}

REFUSAL_REASON = {
    "not_real": "It isn't real",
    "not_makeable": "The Workshop can't make it",
    "living_creature": "It's a living creature",
    "unsafe": "It isn't safe",
    "not_a_wish": "There's no wish in the letter",
    "not_in_catalog": "It isn't in the catalog",
}


def ago(then: datetime, now: datetime | None = None) -> float:
    return ((now or datetime.now(UTC)) - then).total_seconds()


def call_line(call: dict, now: datetime | None = None) -> str:
    """'The Workshop is slow today (12s), try 3 of 13' and friends."""
    who = SERVICE.get(call["service"], call["service"])
    Who = who[0].upper() + who[1:]
    try_ = f"try {call['attempt']} of {MAX_ATTEMPTS}"
    state = call["state"]
    if state == "in_flight":
        waited = ago(call["started_at"], now)
        if waited >= SLOW_AFTER_S:
            return f"{Who} is slow today ({waited:.0f}s), {try_}"
        return f"Asking {who}: {OP.get(call['op'], call['op'])}"
    if state in ("error", "timeout", "rate_limited"):
        why = {
            "error": "had a hiccup",
            "timeout": "didn't answer in time",
            "rate_limited": "is too busy",
        }[state]
        return f"{Who} {why}, trying again ({try_})"
    if state == "rejected":
        return f"{Who} said no; undoing what was done"
    return ""


def status_line(letter: dict, last_call: dict | None, now: datetime | None = None) -> str:
    """One line for the inbox row."""
    status = letter["status"]
    if status == "granting" and last_call:
        line = call_line(last_call, now)
        if line:
            return line
    if status in ("awaiting_elf", "booked", "refused", "stuck") or not letter.get("status_detail"):
        return STATUS.get(status, status)
    return letter["status_detail"]
