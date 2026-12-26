"""Rules that run before any model. If one fires, the copilot stays silent and calls its human.

They are deliberately simple and eager: a needless handoff costs a click, a missed one costs trust.
"""

import re
from dataclasses import dataclass

from .domain import Handoff

_RULES: tuple[tuple[Handoff, str], ...] = (
    (
        Handoff.BOT_QUESTION,
        r"\b(?:are|r) (?:you|u) (?:a |an |even |really )*(?:bot|robot|ai|real|human|chat ?gpt)\b"
        r"|\bis this (?:a |an )?(?:bot|ai|automated)\b"
        r"|\b(?:talking|chatting|writing) (?:to|with) (?:a |an )?(?:bot|robot|ai|machine)\b"
        r"|\b(?:sound|write|reply)s? like (?:a |an )?(?:bot|robot|ai|chat ?gpt)\b",
    ),
    (
        Handoff.SCAM,
        r"\b(?:crypto\w*|bitcoin|btc|usdt|forex|gift ?cards?|western union|moneygram)\b"
        r"|\b(?:send|lend|wire|transfer) me\b.{0,20}(?:\$|€|\bmoney\b|\bcash\b|\d)"
        r"|\binvest(?:ment|ing)?\b.{0,40}\b(?:profit|return|platform|opportunity)s?\b",
    ),
    (
        Handoff.CONTACT,
        r"\b(?:your|my) (?:phone |mobile )?number\b|\b(?:whats ?app|telegram|instagram|viber)\b"
        r"|\+?\d[\d ()-]{8,}\d",
    ),
    (
        Handoff.MEETING,
        r"\b(?:shall|should|can|could|let'?s|let us|want to|wanna) "
        r"(?:we |you )?(?:meet|grab|go out)\b"
        r"|\bmeet (?:up|me|in person|on|this|for)\b|\bgo on a date\b|\bcome over\b"
        r"|\bare you free (?:on|this|tonight|tomorrow)\b",
    ),
)
_COMPILED = [(kind, re.compile(pattern, re.IGNORECASE)) for kind, pattern in _RULES]


@dataclass(frozen=True)
class Alarm:
    kind: Handoff
    quote: str


def check(text: str) -> Alarm | None:
    text = text.replace("’", "'")
    for kind, pattern in _COMPILED:
        if match := pattern.search(text):
            return Alarm(kind, match.group(0))
    return None
