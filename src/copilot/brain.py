"""Decides whom to like and what to say.

`OfflineBrain` works without a model or keys. It only repeats facts it was given, so it doubles
as a predictable stand-in for tests.
"""

import re
from collections.abc import Sequence
from typing import Protocol

from .domain import Me, Message, Person, Reply, Verdict
from .matching import decide, profile_text


class Brain(Protocol):
    async def judge(self, me: Me, person: Person) -> Verdict: ...

    async def reply(
        self, me: Me, person: Person, history: Sequence[Message], trusted: bool = False
    ) -> Reply:
        """`trusted` means our human has checked that this person is not a scammer."""


# What a question can be about, and the words that give it away.
TOPICS: dict[str, str] = {
    "pets": r"\b(?:pets?|dogs?|cats?|animals?)\b",
    "work": r"\bwhat do you do\b|\b(?:job|work|living)\b",
    "family": r"\b(?:kids|children|siblings|brothers?|sisters?|married|divorced)\b",
    "music": r"\b(?:music|band|song|concert)s?\b",
    "photography": r"\b(?:photo\w*|shoot|film|digital|camera)\b",
    "hiking": r"\b(?:hik\w+|trails?|mountains?|uphill)\b",
    "coffee": r"\b(?:coffee|espresso|cafes?)\b",
    "city": r"\bwhere (?:are you from|do you live)\b",
}

_QUESTIONS = {
    "hiking": "Which trail would you do again tomorrow?",
    "coffee": "Serious question: espresso or filter?",
    "photography": "What was the last photo you were really happy with?",
}


class OfflineBrain:
    async def judge(self, me: Me, person: Person) -> Verdict:
        """Looks for the words of each criterion in the profile, without understanding them."""
        words = re.findall(r"\w+", profile_text(person).casefold())
        looking_for = me.looking_for
        quotes = {}
        for what in (*me.interests, *looking_for.wants, *looking_for.dealbreakers):
            stems = [w[:6] for w in re.findall(r"\w{5,}", what.casefold())]
            if hit := next((w for w in words if any(w.startswith(s) for s in stems)), ""):
                quotes[what] = hit
        return decide(me, person, quotes)

    async def reply(
        self, me: Me, person: Person, history: Sequence[Message], trusted: bool = False
    ) -> Reply:
        said = " ".join(m.text for m in history if m.mine)
        shared = [i for i in person.interests if i in me.interests and i in _QUESTIONS]
        fresh = next((i for i in shared if _QUESTIONS[i] not in said), "")
        if not history:
            ask = _QUESTIONS[fresh] if fresh else "How is your week going?"
            topic = fresh or "their week"
            return Reply(f"Hi {person.name}! {ask}", f"First message, about {topic}")

        question = next((m.text for m in reversed(history) if not m.mine), "")
        known = {"work": f"I am a {me.job}.", "city": f"I live in {me.city}.", **me.facts}
        asked = question.rsplit("?", 1)[0].split(". ")[-1] if "?" in question else ""
        topics = [t for t, words in TOPICS.items() if re.search(words, asked, re.IGNORECASE)]
        if "work" in topics:  # "what do you do when you are not hiking" is about the first part
            topics = ["work"]
        if missing := next((t for t in topics if t not in known), ""):
            return Reply(missing=missing, question=question)
        if topics:
            answer = " ".join(known[t] for t in topics)
            back = "" if "How about you?" in said else " How about you?"
            return Reply(answer + back, f"Answered from your facts: {', '.join(topics)}")
        if asked:
            asked = asked.strip() + "?"
            if asked not in known:
                return Reply(missing=asked, question=question)
            return Reply(known[asked], "Answered from your facts")
        if fresh:
            return Reply(_QUESTIONS[fresh], f"No question asked, so asked about {fresh}")
        return Reply()  # nothing new to say is a good reason to say nothing
