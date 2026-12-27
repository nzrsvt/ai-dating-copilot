"""Shared vocabulary. No browser, database or model details in here."""

from dataclasses import dataclass, field
from enum import StrEnum


class Mode(StrEnum):
    DRAFTS = "drafts"  # a person approves every message
    AUTOPILOT = "autopilot"  # messages go out by themselves, marked as written by AI


class Actor(StrEnum):
    COPILOT = "copilot"
    PERSON = "person"


class Handoff(StrEnum):
    BOT_QUESTION = "bot_question"
    SCAM = "scam"
    MEETING = "meeting"
    CONTACT = "contact"
    MISSING_FACT = "missing_fact"


@dataclass(frozen=True)
class Person:
    id: str
    name: str
    age: int
    city: str
    job: str
    bio: str
    interests: tuple[str, ...]


@dataclass(frozen=True)
class Message:
    id: str
    mine: bool
    text: str


@dataclass(frozen=True)
class LookingFor:
    """Age and cities are checked by code. The rest is up to the model, which has to quote."""

    age_from: int = 18
    age_to: int = 120
    cities: tuple[str, ...] = ()  # empty means anywhere
    wants: tuple[str, ...] = ()
    dealbreakers: tuple[str, ...] = ()


@dataclass
class Me:
    """Everything the copilot is allowed to say about its human."""

    name: str
    age: int
    city: str
    job: str
    interests: tuple[str, ...]
    facts: dict[str, str] = field(default_factory=dict)  # topic -> what to say about it
    looking_for: LookingFor = field(default_factory=LookingFor)


DEMO_ME = Me(  # fictional
    name="Danylo",
    age=29,
    city="Lviv",
    job="product designer",
    interests=("hiking", "photography", "coffee"),
    facts={
        "hiking": "I walk in the Carpathians about twice a month.",
        "photography": "Film, on an old Zenit. Slow, and I like it that way.",
        "coffee": "Filter in the morning, espresso after lunch.",
    },
    looking_for=LookingFor(
        age_from=25,
        age_to=35,
        wants=("loves the outdoors", "reads books"),
        dealbreakers=("lives for nightclubs",),
    ),
)


@dataclass(frozen=True)
class Verdict:
    like: bool
    reason: str
    checks: tuple[str, ...] = ()  # each criterion, with the words in the profile behind it


@dataclass(frozen=True)
class Reply:
    """A text to send, or a reason to call the human. Nothing at all means: stay quiet."""

    text: str = ""
    reason: str = ""
    missing: str = ""
    alarm: Handoff | None = None
    question: str = ""  # what they wrote, when the human is needed
