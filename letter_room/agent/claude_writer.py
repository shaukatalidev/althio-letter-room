"""Write Santa's reply with Claude. The caller checks the text (`replies.check_reply`) and
falls back to a template if it breaks a rule; this module only builds the request and reads
the answer.
"""

import json
from pathlib import Path
from typing import Any

from letter_room.agent import llm
from letter_room.agent.claude_reader import model_name
from letter_room.agent.replies import ReplyFacts

PROMPT_VERSION = "reply-v1"
PROMPT = (Path(__file__).parent / "prompts" / "reply_v1.md").read_text()
EFFORT = "low"
MAX_TOKENS = 1500

KIND_TEXT = {
    "refusal": "a refusal",
    "need_more_time": "need more time (the wish can't be promised this year)",
    "confirmation": "a confirmation",
}
REASON_TEXT = {
    "not_real": "Not real or can't be made",
    "not_makeable": "Not real or can't be made",
    "living_creature": "A living creature",
    "unsafe": "Unsafe",
    "not_a_wish": "Not a wish",
    "not_in_catalog": "Not in the catalog",
    "elf_declined": "An Elf decided not to",
    "no_answer": "No answer in time",
    "workshop_failed": "The Workshop couldn't finish it",
    "booked": "Booked",
}


class Declined(Exception):
    """The model would not write this reply."""


class BadReply(Exception):
    """The answer was cut off or didn't fit the schema."""


def reason(facts: ReplyFacts) -> str:
    if facts.why == "policy":
        return REASON_TEXT.get(facts.refusal_reason or "not_in_catalog", "Not in the catalog")
    return REASON_TEXT[facts.why]


def facts_text(facts: ReplyFacts) -> str:
    lines = [
        f"Child's name: {facts.child_name}",
        f"Reply: {KIND_TEXT[facts.kind]}",
        f"Reason: {reason(facts)}",
        f"What they asked for: {', '.join(facts.asked_for) or 'nothing in particular'}",
    ]
    if facts.kind == "confirmation":
        lines.append(f"Booked: {', '.join(facts.toys)}")
    return "\n".join(lines)


SCHEMA = {
    "type": "object",
    "properties": {"reply": {"type": "string"}},
    "required": ["reply"],
    "additionalProperties": False,
}


def build_request(facts: ReplyFacts, body: str) -> dict[str, Any]:
    return {
        "model": model_name(),
        "max_tokens": MAX_TOKENS,
        # The instructions are the same for every letter, so they are cached on their own.
        "system": [{"type": "text", "text": PROMPT, "cache_control": {"type": "ephemeral"}}],
        "messages": [
            {"role": "user", "content": f"{facts_text(facts)}\n\n<letter>\n{body}\n</letter>"}
        ],
        "output_config": {
            "effort": EFFORT,
            "format": {"type": "json_schema", "schema": SCHEMA},
        },
        "betas": [llm.FALLBACK_BETA],
        "fallbacks": "default",
    }


def parse(response: dict[str, Any]) -> str:
    stop = response.get("stop_reason")
    if stop == "refusal":
        raise Declined("the model declined to write this reply")
    if stop == "max_tokens":
        raise BadReply("the reply was cut off at max_tokens")
    try:
        reply = json.loads(llm.response_text(response))["reply"]
    except (json.JSONDecodeError, KeyError, TypeError) as e:
        raise BadReply(f"the reply didn't fit the schema: {e}") from e
    if not isinstance(reply, str) or not reply.strip():
        raise BadReply("the reply was empty")
    return reply.strip()


async def write(
    facts: ReplyFacts, body: str, mode: str, caller: llm.Caller | None = None
) -> tuple[str, str]:
    """Returns (reply text, cassette key)."""
    key, response = await llm.complete(build_request(facts, body), mode, caller)
    return parse(response), key
