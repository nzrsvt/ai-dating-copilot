import json

import httpx
import pytest

from copilot.domain import DEMO_ME, Handoff, Message, Mode
from copilot.openai_brain import OpenAIBrain

from .test_engine import person, settle, start, store  # noqa: F401


def model(**answer):
    """A model that always gives this answer. Remembers what it was asked."""
    asked = []
    nothing = dict.fromkeys(("handoff", "asked_about_me", "answered_by"))
    full = nothing | {"topic": "", "text": "", "statements": []} | answer

    def respond(request):
        asked.append(json.loads(request.content))
        message = {"content": json.dumps(full)}
        usage = {"total_tokens": 10}
        return httpx.Response(200, json={"choices": [{"message": message}], "usage": usage})

    brain = OpenAIBrain("key", "some-model", httpx.MockTransport(respond))
    return brain, asked


HERS = [Message("m1", False, "Do you like the sea?")]


async def test_reply_backed_by_facts_goes_through():
    brain, asked = model(
        asked_about_me="coffee?",
        answered_by="coffee",
        text="Filter, always.",
        statements=[{"statement": "drinks filter", "fact": "coffee"}],
    )
    reply = await brain.reply(DEMO_ME, person(), HERS)
    assert reply.text == "Filter, always."
    assert "coffee" in reply.reason
    assert asked[0]["response_format"]["json_schema"]["strict"] is True


async def test_question_without_a_fact_goes_to_the_human_whatever_the_model_wrote():
    brain, _ = model(asked_about_me="Likes the sea?", topic="Sea", text="I sail every weekend!")
    reply = await brain.reply(DEMO_ME, person(), HERS)
    assert (reply.text, reply.missing, reply.question) == ("", "sea", HERS[0].text)


async def test_statement_without_a_fact_is_not_sent():
    brain, _ = model(text="I sail a lot!", statements=[{"statement": "sails", "fact": None}])
    assert (await brain.reply(DEMO_ME, person(), HERS)).missing == HERS[0].text.lower()


@pytest.mark.parametrize(
    "answer",
    [
        {"text": ""},
        {"text": "Hi! I sail a lot!", "statements": [{"statement": "sails", "fact": None}]},
    ],
)
async def test_a_match_always_gets_a_first_message(answer):
    brain, _ = model(**answer)
    reply = await brain.reply(DEMO_ME, person(), [])
    assert reply.text.startswith("Hi Emma!")
    assert "sail" not in reply.text


async def test_criteria_come_from_a_closed_list_and_quotes_are_checked():
    found = [
        {"criterion": "hiking", "quote": "Hiking."},
        {"criterion": "reads books", "quote": "a novel every week"},  # not in the profile
    ]
    brain, asked = model(matches=found)
    verdict = await brain.judge(DEMO_ME, person())
    assert (verdict.like, verdict.reason) == (True, "You both like hiking")
    assert verdict.checks == ("✓ hiking: “Hiking”",)
    schema = asked[0]["response_format"]["json_schema"]["schema"]
    allowed = schema["properties"]["matches"]["items"]["properties"]["criterion"]["enum"]
    looking_for = DEMO_ME.looking_for
    assert allowed == [*DEMO_ME.interests, *looking_for.wants, *looking_for.dealbreakers]


async def test_model_can_only_name_facts_that_exist():
    brain, asked = model(text="Ok")
    await brain.reply(DEMO_ME, person(), HERS)
    schema = asked[0]["response_format"]["json_schema"]["schema"]
    allowed = schema["properties"]["answered_by"]["enum"]
    assert set(allowed) == {"name", "age", "city", "work", *DEMO_ME.facts, None}


async def test_long_chats_are_cut():
    brain, asked = model(text="Ok")
    history = [Message(str(i), False, f"line {i}") for i in range(50)]
    await brain.reply(DEMO_ME, person(), history)
    chat = json.loads(asked[0]["messages"][1]["content"])["chat"]
    assert [m["text"] for m in chat] == [f"line {i}" for i in range(38, 50)]


async def test_api_failure_is_raised_for_the_engine_to_retry():
    transport = httpx.MockTransport(lambda _: httpx.Response(500))
    with pytest.raises(httpx.HTTPStatusError):
        await OpenAIBrain("key", "m", transport).judge(DEMO_ME, person())


async def test_model_can_call_the_human_and_the_human_can_overrule_it(start, store):  # noqa: F811
    await store.set_mode(Mode.AUTOPILOT)
    site, engine = start(person())
    await settle(engine)
    engine._brain, _ = model(handoff="scam")
    site.says("emma", "My uncle knows a sure way to double your savings")
    await settle(engine)
    assert [c.handoff for c in await store.handoffs()] == [Handoff.SCAM]

    engine._brain, asked = model(text="Tell me more about your uncle")
    await store.update_chat("emma", handoff=None, needs_human=False, trusted=True, revisit=True)
    await settle(engine)
    assert await store.handoffs() == []
    assert site.chats["emma"][-1].text == "Tell me more about your uncle"
    schema = asked[0]["response_format"]["json_schema"]["schema"]
    assert "scam" not in schema["properties"]["handoff"]["enum"]
