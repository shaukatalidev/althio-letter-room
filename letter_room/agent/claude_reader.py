"""Read a letter with Claude. The answer is a `Reading`, constrained by a JSON schema whose
`sku` is an enum of the current catalog, so the model cannot name a toy we don't have.
"""

import json
import os
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from letter_room.agent import llm
from letter_room.agent.schema import CatalogItem, Reading

DEFAULT_PROMPT = "read-v3"  # chosen by eval: see DECISIONS.md
PROMPTS = Path(__file__).parent / "prompts"
DEFAULT_MODEL = "claude-sonnet-5-5"
EFFORT = "low"  # a classification; raise it if the eval says so
MAX_TOKENS = 2000

CATEGORIES = [
    "clear", "vague", "contradictory", "impossible", "unsafe", "not_a_wish", "concerning"
]  # fmt: skip
REFUSAL_REASONS = [
    "not_real", "not_makeable", "living_creature", "unsafe", "not_a_wish", "not_in_catalog"
]  # fmt: skip


class BadReading(Exception):
    """The model's answer was cut off or didn't fit the schema. Worth retrying."""


def prompt_version() -> str:
    """READ_PROMPT picks the prompt file (read-v2 → prompts/read_v2.md), for comparing in eval."""
    return os.environ.get("READ_PROMPT") or DEFAULT_PROMPT


def model_name() -> str:
    return os.environ.get("LLM_MODEL") or DEFAULT_MODEL


def _nullable(schema: dict[str, Any]) -> dict[str, Any]:
    return {"anyOf": [schema, {"type": "null"}]}


def reading_schema(catalog: list[CatalogItem]) -> dict[str, Any]:
    skus = sorted(c.sku for c in catalog)
    item = {
        "type": "object",
        "properties": {
            # The API refuses an empty enum; with no catalog, no toy can be named.
            "sku": _nullable({"type": "string", "enum": skus}) if skus else {"type": "null"},
            "asked_for": {"type": "string"},
            "qty": {"type": "integer"},
        },
        "required": ["sku", "asked_for", "qty"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {
            "items": {"type": "array", "items": item},
            "category": {"type": "string", "enum": CATEGORIES},
            "grantable": {"type": "boolean"},
            "confidence": {"type": "number"},
            "refusal_reason": _nullable({"type": "string", "enum": REFUSAL_REASONS}),
            "reasoning_summary": {"type": "string"},
            "needs_elf_because": _nullable({"type": "string"}),
        },
        "required": [
            "items",
            "category",
            "grantable",
            "confidence",
            "refusal_reason",
            "reasoning_summary",
            "needs_elf_because",
        ],
        "additionalProperties": False,
    }


def system_prompt(catalog: list[CatalogItem]) -> str:
    lines = "\n".join(f"{c.sku}: {c.name}" for c in sorted(catalog, key=lambda c: c.sku))
    prompt = (PROMPTS / f"{prompt_version().replace('-', '_')}.md").read_text()
    return prompt.replace("{catalog}", lines)


def build_request(body: str, catalog: list[CatalogItem]) -> dict[str, Any]:
    """The whole request. Its hash is the cassette key, so keep it deterministic."""
    return {
        "model": model_name(),
        "max_tokens": MAX_TOKENS,
        # The instructions and catalog are the same for every letter: cache them once.
        "system": [
            {"type": "text", "text": system_prompt(catalog), "cache_control": {"type": "ephemeral"}}
        ],
        "messages": [{"role": "user", "content": f"<letter>\n{body}\n</letter>"}],
        "output_config": {
            "effort": EFFORT,
            "format": {"type": "json_schema", "schema": reading_schema(catalog)},
        },
        "betas": [llm.FALLBACK_BETA],
        "fallbacks": "default",
    }


DECLINED = Reading(
    items=[],
    category="concerning",
    grantable=False,
    confidence=0.0,
    reasoning_summary="The model declined to read this letter.",
    needs_elf_because="the model declined to read this letter; a person should read it",
)


def parse(response: dict[str, Any]) -> Reading:
    stop = response.get("stop_reason")
    if stop == "refusal":
        # Never refuse or grant on the model's say-so when it won't read the letter.
        return DECLINED
    if stop == "max_tokens":
        raise BadReading("the reading was cut off at max_tokens")
    try:
        return Reading.model_validate(json.loads(llm.response_text(response)))
    except (json.JSONDecodeError, ValidationError) as e:
        raise BadReading(f"the reading didn't fit the schema: {e}") from e


async def read(
    body: str, catalog: list[CatalogItem], mode: str, caller: llm.Caller | None = None
) -> tuple[Reading, str, str]:
    """Returns (reading, model that answered, cassette key)."""
    request = build_request(body, catalog)
    key, response = await llm.complete(request, mode, caller)
    return parse(response), response.get("model") or request["model"], key
