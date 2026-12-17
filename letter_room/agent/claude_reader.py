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

PROMPT_VERSION = "read-v1"
PROMPT = (Path(__file__).parent / "prompts" / "read_v1.md").read_text()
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


def model_name() -> str:
    return os.environ.get("LLM_MODEL") or DEFAULT_MODEL


def _nullable(schema: dict[str, Any]) -> dict[str, Any]:
    return {"anyOf": [schema, {"type": "null"}]}


def reading_schema(catalog: list[CatalogItem]) -> dict[str, Any]:
    skus = sorted(c.sku for c in catalog)
    item = {
        "type": "object",
        "properties": {
            "sku": _nullable({"type": "string", "enum": skus}),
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
    return PROMPT.replace("{catalog}", lines)


def build_request(body: str, catalog: list[CatalogItem]) -> dict[str, Any]:
    """The whole request. Its hash is the cassette key, so keep it deterministic."""
    return {
        "model": model_name(),
        "max_tokens": MAX_TOKENS,
        "system": system_prompt(catalog),
        "messages": [{"role": "user", "content": f"<letter>\n{body}\n</letter>"}],
        "output_config": {
            "effort": EFFORT,
            "format": {"type": "json_schema", "schema": reading_schema(catalog)},
        },
        "cache_control": {"type": "ephemeral"},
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
    text = "".join(b.get("text", "") for b in response.get("content", []) if b["type"] == "text")
    try:
        return Reading.model_validate(json.loads(text))
    except (json.JSONDecodeError, ValidationError) as e:
        raise BadReading(f"the reading didn't fit the schema: {e}") from e


async def read(
    body: str, catalog: list[CatalogItem], mode: str, caller: llm.Caller | None = None
) -> tuple[Reading, str, str]:
    """Returns (reading, model that answered, cassette key)."""
    request = build_request(body, catalog)
    key, response = await llm.complete(request, mode, caller)
    return parse(response), response.get("model") or request["model"], key
