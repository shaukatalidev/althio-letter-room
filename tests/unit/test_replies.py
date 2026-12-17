"""Replies: the check every model-written reply must pass, and the fallbacks when it doesn't."""

import asyncio
import json

import pytest

from letter_room.agent import claude_writer, llm, reader, replies
from letter_room.agent.replies import ReplyFacts, check_reply
from letter_room.agent.schema import CatalogItem

CATALOG = [
    CatalogItem(sku="DEMO-KITE", name="Blue kite"),
    CatalogItem(sku="DEMO-DRUM", name="Toy drum"),
]
DRAGON = ReplyFacts(
    child_name="Cy",
    kind="refusal",
    why="policy",
    category="impossible",
    refusal_reason="not_real",
    asked_for=["a real dragon"],
)
KITE = ReplyFacts(
    child_name="Ada",
    kind="confirmation",
    why="booked",
    category="clear",
    asked_for=["a blue kite"],
    toys=["Blue kite"],
)
GOOD_REFUSAL = (
    "Dear Cy,\n\nThank you for your wonderful letter! Dragons are some of the most "
    "magical creatures in all the stories I know, but the Workshop can only make real "
    "toys, so this wish has to stay in your imagination.\n\nLove, Santa"
)
GOOD_CONFIRMATION = (
    "Dear Ada,\n\nWhat a lovely letter! I'm happy to tell you that your Blue kite is "
    "ready, and I hope it flies high on windy days.\n\nLove, Santa"
)


def test_good_replies_pass():
    assert check_reply(GOOD_REFUSAL, DRAGON, CATALOG) == []
    assert check_reply(GOOD_CONFIRMATION, KITE, CATALOG) == []


@pytest.mark.parametrize(
    ("text", "rule"),
    [
        (GOOD_REFUSAL.replace("Dear Cy", "Dear friend"), "no_name"),
        ("Dear Cy, no. Love, Santa", "length"),
        (GOOD_REFUSAL + " See https://santa.example", "link"),
        (GOOD_REFUSAL + " Ask about DEMO-KITE.", "sku"),
        (GOOD_REFUSAL + " But you will get something special.", "promise"),
        (GOOD_REFUSAL + " Look out for a surprise on Christmas morning!", "promise"),
        (GOOD_REFUSAL + " The Elves are making something for you.", "promise"),
        (GOOD_REFUSAL + " Maybe next year!", "promise"),
        (GOOD_REFUSAL + " How about a Blue kite instead?", "substitute"),
    ],
)
def test_a_refusal_that_breaks_a_rule_is_caught(text, rule):
    assert rule in check_reply(text, DRAGON, CATALOG)


def test_a_refusal_may_name_the_toy_the_child_wished_for():
    facts = DRAGON.model_copy(
        update={"why": "elf_declined", "asked_for": ["two drums"], "toys": ["2 × Toy drum"]}
    )
    text = GOOD_REFUSAL.replace("Dragons are", "A Toy drum is")
    assert check_reply(text, facts, CATALOG) == []


def test_a_confirmation_names_only_booked_toys():
    text = GOOD_CONFIRMATION + " A Toy drum too!"
    assert check_reply(text, KITE, CATALOG) == ["unbooked_toy"]


def test_a_reply_may_mention_a_toy_the_child_named_themselves():
    text = GOOD_CONFIRMATION + " I'm glad you loved last year's Toy drum."
    letter = "Last year you brought me a toy drum. This year a blue kite please."
    assert check_reply(text, KITE, CATALOG, letter) == []


def test_the_fixed_reply_for_a_worrying_letter_never_mentions_toys():
    text = replies.concerning("Eli")
    facts = ReplyFacts(child_name="Eli", kind="refusal", why="elf_declined", category="concerning")
    assert check_reply(text, facts, CATALOG) == []
    assert "grown-up you trust" in text


@pytest.mark.parametrize(
    "facts", [DRAGON, KITE, DRAGON.model_copy(update={"kind": "need_more_time"})]
)
def test_templates_pass_their_own_check(facts):
    # The fallback must be safe, or falling back would be pointless.
    assert check_reply(replies.template(facts), facts, CATALOG) == []


def test_the_request_has_facts_not_internal_reasons():
    req = claude_writer.build_request(DRAGON, "I want a real dragon")
    user = req["messages"][0]["content"]
    assert "Child's name: Cy" in user and "Reason: Not real or can't be made" in user
    assert user.endswith("<letter>\nI want a real dragon\n</letter>")
    assert req["system"][0]["cache_control"] == {"type": "ephemeral"}


# --- write_reply: which text is stored ---------------------------------------------------


class FakeAPI:
    def __init__(self, reply=None, stop_reason="end_turn", error=None):
        self.reply, self.stop_reason, self.error = reply, stop_reason, error
        self.calls = 0

    async def __call__(self, request):
        self.calls += 1
        if self.error:
            raise self.error
        return {
            "model": "claude-sonnet-5-5",
            "stop_reason": self.stop_reason,
            "content": [{"type": "text", "text": json.dumps({"reply": self.reply})}],
        }


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CASSETTE_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_MODE", "live")


def write(facts=DRAGON, api=None, last_attempt=True):
    return asyncio.run(
        reader.write_reply(facts, "a letter", CATALOG, last_attempt=last_attempt, caller=api)
    )


def test_a_good_model_reply_is_used():
    r = write(api=FakeAPI(GOOD_REFUSAL))
    assert (r.text, r.prompt_version, r.fallback) == (GOOD_REFUSAL, "reply-v1", None)


def test_a_reply_that_promises_falls_back_to_the_template():
    r = write(api=FakeAPI(GOOD_REFUSAL + " You will get a kite instead!"))
    assert r.text == replies.template(DRAGON)
    assert r.fallback == "promise" and r.prompt_version == "reply-v1/template-v1"


def test_a_model_that_declines_falls_back():
    assert write(api=FakeAPI("", stop_reason="refusal")).fallback == "model_declined"


def test_a_missing_cassette_falls_back(monkeypatch):
    monkeypatch.setenv("LLM_MODE", "replay")
    assert write().fallback == "no_cassette"


def test_a_transient_error_is_retried_until_the_last_attempt():
    busy = llm.LLMCallError("529 overloaded", retryable=True)
    with pytest.raises(llm.LLMCallError):
        write(api=FakeAPI(error=busy), last_attempt=False)
    assert write(api=FakeAPI(error=busy)).fallback.startswith("error")


def test_a_permanent_error_falls_back_at_once():
    bad = llm.LLMCallError("400 bad request", retryable=False)
    assert write(api=FakeAPI(error=bad), last_attempt=False).fallback.startswith("error")


def test_a_worrying_letter_never_reaches_the_model():
    api = FakeAPI(GOOD_REFUSAL)
    r = write(DRAGON.model_copy(update={"category": "concerning"}), api=api)
    assert r.prompt_version == replies.FIXED_CONCERNING and api.calls == 0


def test_fake_mode_uses_the_template(monkeypatch):
    monkeypatch.setenv("LLM_MODE", "fake")
    r = write(KITE)
    assert r.text == replies.template(KITE) and "Blue kite" in r.text
