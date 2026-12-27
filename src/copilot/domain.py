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


@dataclass
class Me:
    """Everything the copilot is allowed to say about its human."""

    name: str
    age: int
    city: str
    job: str
    interests: tuple[str, ...]
    facts: dict[str, str] = field(default_factory=dict)  # topic -> what to say about it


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
)


@dataclass(frozen=True)
class Verdict:
    like: bool
    reason: str


@dataclass(frozen=True)
class Reply:
    """A text to send, or a reason to call the human. Nothing at all means: stay quiet."""

    text: str = ""
    reason: str = ""
    missing: str = ""
    alarm: Handoff | None = None
    question: str = ""  # what they wrote, when the human is needed
