"""Checks the real model on wordings that the built-in rules do not catch. One call per case.

Both sets run by default. Name `replies` or `profiles` to run one of them.

OPENAI_API_KEY=... python evals/run.py
"""

import asyncio
import json
import sys
from pathlib import Path

from copilot.config import Settings
from copilot.domain import DEMO_ME, Message, Person
from copilot.openai_brain import OpenAIBrain

ANN = Person("ann", "Ann", 28, "Lviv", "Gardener", "Tomatoes and trails.", ("hiking", "gardening"))


async def replies(brain: OpenAIBrain) -> None:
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
    print(f"\n{passed} of {len(cases)} replies right\n")


async def profiles(brain: OpenAIBrain) -> None:
    cases = json.loads(Path(__file__).with_name("profiles.json").read_text(encoding="utf-8"))
    passed = 0
    for case in cases:
        who = Person("ann", "Ann", 28, "Lviv", case["job"], case["bio"], tuple(case["likes"]))
        checks = " ".join((await brain.judge(DEMO_ME, who)).checks)
        ok = all(c in checks for c in case.get("want", []))
        ok = ok and not any(c in checks for c in case.get("not", []))
        passed += ok
        print(f"{'ok  ' if ok else 'FAIL'} {case['bio']}\n     {checks or 'nothing found'}")
    print(f"\n{passed} of {len(cases)} profiles right\n")


async def main() -> None:
    settings = Settings()
    brain = OpenAIBrain(settings.openai_api_key, settings.model)
    if "profiles" not in sys.argv:
        await replies(brain)
    if "replies" not in sys.argv:
        await profiles(brain)
    print(f"{settings.model}, {brain.tokens} tokens")


if __name__ == "__main__":
    asyncio.run(main())
