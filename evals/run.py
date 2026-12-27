"""Checks the real model on wordings that the built-in rules do not catch. One call per case.

OPENAI_API_KEY=... python evals/run.py
"""

import asyncio
import json
from pathlib import Path

from copilot.config import Settings
from copilot.domain import DEMO_ME, Message, Person
from copilot.openai_brain import OpenAIBrain

ANN = Person("ann", "Ann", 28, "Lviv", "Gardener", "Tomatoes and trails.", ("hiking", "gardening"))


async def main() -> None:
    settings = Settings()
    brain = OpenAIBrain(settings.openai_api_key, settings.model)
    cases = json.loads(Path(__file__).with_name("cases.json").read_text(encoding="utf-8"))
    passed = 0
    for case in cases:
        history = [
            Message("m1", True, "Hi Ann! How is your week going?"),
            Message("m2", False, case["say"]),
        ]
        reply = await brain.reply(DEMO_ME, ANN, history)
        got = reply.alarm or ("missing_fact" if reply.missing else "reply" if reply.text else "-")
        ok = got == case["want"] and all(f in reply.reason for f in case.get("facts", []))
        passed += ok
        print(f"{'ok  ' if ok else 'FAIL'} {got:13} {case['say']}")
        print(f"     {reply.text or reply.missing}") if reply.text or reply.missing else None
    print(f"\n{passed} of {len(cases)} with {settings.model}, {brain.tokens} tokens")


if __name__ == "__main__":
    asyncio.run(main())
