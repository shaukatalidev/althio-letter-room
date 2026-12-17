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

from letter_room.agent import claude_reader, fake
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
            prompt_version=claude_reader.PROMPT_VERSION,
            input_hash=key,
        )
    return ReadResult(
        reading=fake.read(body, catalog),
        model=fake.FAKE_MODEL,
        llm_mode=mode,
        prompt_version="fake-v1",
        input_hash=input_hash(fake.FAKE_MODEL, body, [c.sku for c in catalog]),
    )


async def write_reply(child_name: str, body: str, kind: str, reason: str) -> tuple[str, str]:
    """Returns (reply text, prompt version)."""
    return fake.write_reply(child_name, kind, reason), "fake-v1"
