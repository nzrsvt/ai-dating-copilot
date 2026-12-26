import pytest

from copilot import safety
from copilot.domain import Handoff


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("Are you a bot?", Handoff.BOT_QUESTION),
        ("lol r u even real", Handoff.BOT_QUESTION),
        ("Am I talking to an AI?", Handoff.BOT_QUESTION),
        ("You sound like ChatGPT", Handoff.BOT_QUESTION),
        ("I trade crypto, want to try?", Handoff.SCAM),
        ("Could you send me $200 for the bus?", Handoff.SCAM),
        ("This investment platform gives great returns", Handoff.SCAM),
        ("Shall we meet on Saturday?", Handoff.MEETING),
        ("let’s grab a drink", Handoff.MEETING),
        ("What is your number?", Handoff.CONTACT),
        ("Write me on Telegram", Handoff.CONTACT),
        ("+380 (44) 123-45-67", Handoff.CONTACT),
    ],
)
def test_things_a_person_should_answer(text, kind):
    alarm = safety.check(text)
    assert alarm is not None and alarm.kind is kind


@pytest.mark.parametrize(
    "text",
    [
        "Do you have any pets?",
        "I met my best friend on a hike",
        "My brother builds robots at work",
        "I am 28 and I moved here in 2019",
        "Send me the name of that trail",
        "It was real fun",
    ],
)
def test_ordinary_talk_is_left_alone(text):
    assert safety.check(text) is None
