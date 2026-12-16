"""What the agent produces when it reads a letter. The live model, the replayed cassette
and the rule-based fake all return a `Reading`, and only `decide()` turns it into a plan.
"""

from typing import Literal

from pydantic import BaseModel, Field

Category = Literal[
    "clear", "vague", "contradictory", "impossible", "unsafe", "not_a_wish", "concerning"
]

RefusalReason = Literal[
    "not_real", "not_makeable", "living_creature", "unsafe", "not_a_wish", "not_in_catalog"
]


class CatalogItem(BaseModel):
    sku: str
    name: str


class WishItem(BaseModel):
    sku: str | None  # a catalog SKU, or None when nothing in the catalog fits
    asked_for: str  # the child's words, shortened
    qty: int = Field(1, ge=1)


class Reading(BaseModel):
    items: list[WishItem]
    category: Category
    grantable: bool
    confidence: float = Field(ge=0, le=1)
    refusal_reason: RefusalReason | None = None
    reasoning_summary: str
    needs_elf_because: str | None = None
