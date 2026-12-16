"""decide(): the deterministic policy between the agent's reading and any side effect.

The model describes the letter; this code decides what happens. Every rule that fires is
recorded on the plan, so the desk can say why a letter was granted, refused or sent to an Elf.
"""

from dataclasses import dataclass, field
from typing import Literal

from letter_room.agent.schema import Reading, WishItem

POLICY_VERSION = "policy-v1"
MIN_CONFIDENCE = 0.7

Decision = Literal["grant", "refuse", "ask_elf"]
REFUSE_CATEGORIES = {"impossible", "unsafe", "not_a_wish"}


@dataclass(frozen=True)
class Rule:
    code: str
    why: str


@dataclass
class Plan:
    decision: Decision
    items: list[WishItem]  # what would be granted; empty when nothing can be
    rules: list[Rule] = field(default_factory=list)

    @property
    def reason(self) -> str:
        return "; ".join(r.why for r in self.rules)


def decide(reading: Reading, catalog_skus: set[str]) -> Plan:
    rules: list[Rule] = []
    # Only real catalog lines can ever be granted. Anything else is described, never built.
    grantable = [i for i in reading.items if i.sku in catalog_skus]
    unknown = [i for i in reading.items if i.sku not in catalog_skus]

    if reading.category == "concerning":
        rules.append(Rule("wellbeing", "the letter suggests the child may need a grown-up's help"))
        return Plan("ask_elf", grantable, rules)

    if reading.category in REFUSE_CATEGORIES or (not grantable and not reading.needs_elf_because):
        reason = reading.refusal_reason or "not_in_catalog"
        rules.append(Rule(f"refuse:{reason}", f"{reading.category} wish ({reason})"))
        return Plan("refuse", [], rules)

    if reading.needs_elf_because:
        rules.append(Rule("agent_asked", reading.needs_elf_because))
    if reading.category in {"vague", "contradictory"}:
        rules.append(Rule(reading.category, f"the wish is {reading.category}"))
    if reading.confidence < MIN_CONFIDENCE:
        rules.append(Rule("low_confidence", f"confidence {reading.confidence:.2f}"))
    if unknown:
        rules.append(Rule("partly_unknown", "some of the wish isn't in the catalog"))
    if len(grantable) > 1:
        rules.append(Rule("several_items", f"{len(grantable)} different toys"))
    if any(i.qty > 1 for i in grantable):
        rules.append(Rule("quantity", "more than one of a toy"))

    if rules or not reading.grantable:
        if not reading.grantable and not rules:
            rules.append(Rule("agent_unsure", "the reader did not mark the wish as grantable"))
        return Plan("ask_elf", grantable, rules)

    rules.append(Rule("clear", f"clear wish for {grantable[0].sku}"))
    return Plan("grant", grantable, rules)
