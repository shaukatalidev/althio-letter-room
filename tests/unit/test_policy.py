"""decide(): the table of rules between a reading and any side effect."""

import pytest

from letter_room.agent.policy import decide
from letter_room.agent.schema import Reading, WishItem

SKUS = {"KITE", "BIKE", "BELL"}


def reading(**kw):
    base = {
        "items": [WishItem(sku="KITE", asked_for="a kite")],
        "category": "clear",
        "grantable": True,
        "confidence": 0.9,
        "reasoning_summary": "x",
    }
    return Reading(**{**base, **kw})


def test_clear_wish_is_granted_exactly_as_asked():
    plan = decide(reading(), SKUS)
    assert plan.decision == "grant"
    assert [i.sku for i in plan.items] == ["KITE"]


@pytest.mark.parametrize("category", ["impossible", "unsafe", "not_a_wish"])
def test_refused_categories_never_carry_items(category):
    plan = decide(reading(category=category, grantable=False, refusal_reason="not_real"), SKUS)
    assert (plan.decision, plan.items) == ("refuse", [])


def test_impossible_wish_is_refused_even_if_the_reader_suggests_a_toy():
    # No substitutes: an approval would be auto-approved and build something never asked for.
    r = reading(category="impossible", grantable=False, refusal_reason="not_real")
    assert decide(r, SKUS).decision == "refuse"


def test_concerning_letter_always_goes_to_a_person():
    plan = decide(reading(category="concerning", items=[]), SKUS)
    assert plan.decision == "ask_elf"
    assert plan.rules[0].code == "wellbeing"


@pytest.mark.parametrize(
    ("kw", "code"),
    [
        ({"confidence": 0.5}, "low_confidence"),
        ({"category": "vague"}, "vague"),
        ({"category": "contradictory"}, "contradictory"),
        ({"items": [WishItem(sku="KITE", asked_for="k", qty=2)]}, "quantity"),
        (
            {"items": [WishItem(sku="KITE", asked_for="k"), WishItem(sku="BIKE", asked_for="b")]},
            "several_items",
        ),
        ({"needs_elf_because": "not sure"}, "agent_asked"),
    ],
)
def test_uncertain_wishes_ask_an_elf(kw, code):
    plan = decide(reading(**kw), SKUS)
    assert plan.decision == "ask_elf"
    assert code in [r.code for r in plan.rules]


def test_invented_sku_is_never_granted():
    plan = decide(reading(items=[WishItem(sku="PONY", asked_for="a pony")]), SKUS)
    assert plan.decision == "refuse"
    assert plan.items == []


def test_nothing_in_catalog_but_reader_wants_a_person():
    plan = decide(
        reading(items=[], category="vague", grantable=False, needs_elf_because="unclear"), SKUS
    )
    assert (plan.decision, plan.items) == ("ask_elf", [])
