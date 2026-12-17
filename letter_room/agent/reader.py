"""Entry points the workflow calls: read a letter, write a reply. LLM_MODE picks the engine.

fake    rule-based, no API key
live    calls Claude
record  calls Claude and saves each response to a cassette
replay  answers from the cassette, no API key
"""

import hashlib
import json
import os
from dataclasses import dataclass

from letter_room.agent import claude_reader, claude_writer, fake, llm, replies
from letter_room.agent.replies import ReplyFacts
from letter_room.agent.schema import CatalogItem, Reading

MODES = ("fake", "live", "record", "replay")


def llm_mode() -> str:
    mode = os.environ.get("LLM_MODE", "fake")
    if mode not in MODES:
        raise ValueError(f"LLM_MODE must be one of {MODES}, got {mode!r}")
    return mode


@dataclass
class ReadResult:
    reading: Reading
    model: str
    llm_mode: str
    prompt_version: str
    input_hash: str


def input_hash(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


async def read_letter(child_name: str, body: str, catalog: list[CatalogItem]) -> ReadResult:
    mode = llm_mode()
    if mode != "fake":
        reading, model, key = await claude_reader.read(body, catalog, mode)
        return ReadResult(
            reading=reading,
            model=model,
            llm_mode=mode,
            prompt_version=claude_reader.prompt_version(),
            input_hash=key,
        )
    return ReadResult(
        reading=fake.read(body, catalog),
        model=fake.FAKE_MODEL,
        llm_mode=mode,
        prompt_version="fake-v1",
        input_hash=input_hash(fake.FAKE_MODEL, body, [c.sku for c in catalog]),
    )


@dataclass
class ReplyResult:
    text: str
    prompt_version: str
    fallback: str | None = None  # why the template was used instead of the model's reply


async def write_reply(
    facts: ReplyFacts,
    body: str,
    catalog: list[CatalogItem],
    *,
    last_attempt: bool = True,
    caller: llm.Caller | None = None,
) -> ReplyResult:
    """Santa's reply. A reply never changes an outcome, so it never fails a letter: anything
    the model gets wrong ends in the safe template, with the reason recorded. Transient errors
    are raised for the task to retry, unless this is its last attempt."""
    if facts.category == "concerning":
        return ReplyResult(replies.concerning(facts.child_name), replies.FIXED_CONCERNING)
    mode = llm_mode()
    if mode == "fake":
        return ReplyResult(replies.template(facts), replies.TEMPLATE)

    def fallback(why: str) -> ReplyResult:
        version = f"{claude_writer.PROMPT_VERSION}/{replies.TEMPLATE}"
        return ReplyResult(replies.template(facts), version, fallback=why)

    try:
        text, _ = await claude_writer.write(facts, body, mode, caller)
    except llm.CassetteMiss:
        return fallback("no_cassette")
    except claude_writer.Declined:
        return fallback("model_declined")
    except (llm.LLMCallError, claude_writer.BadReply) as e:
        if getattr(e, "retryable", True) and not last_attempt:
            raise
        return fallback(f"error: {e}"[:200])
    if problems := replies.check_reply(text, facts, catalog, body):
        return fallback(",".join(problems))
    return ReplyResult(text, claude_writer.PROMPT_VERSION)
