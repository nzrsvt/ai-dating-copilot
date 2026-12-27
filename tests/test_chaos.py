"""Random trouble at random moments. Whatever happens, some things must hold."""

import random

import pytest

from copilot.brain import OfflineBrain
from copilot.domain import DEMO_ME, Mode
from copilot.engine import Engine
from copilot.platforms import SignedOut
from copilot.store import DraftState, Store

from .test_engine import FakeSite, person

LINES = ["Nice.", "Do you like coffee?", "What do you do?", "Ha!", "Any pets?", "Which camera?"]


class ChaoticSite(FakeSite):
    """People write whenever they like, and the connection fails before or after any action."""

    def __init__(self, dice, *deck):
        super().__init__(*deck)
        self.dice = dice
        self.calm = False
        self.alarmed = set()

    async def _trouble(self):
        if self.calm:
            return
        for chat_id in self.chats:
            if self.dice.random() < 0.12:
                alarm = self.dice.random() < 0.15
                self.says(chat_id, "Are you a bot?" if alarm else self.dice.choice(LINES))
                if alarm:
                    self.alarmed.add(chat_id)
        if self.dice.random() < 0.06:
            raise self.dice.choice([SignedOut, TimeoutError])


def with_trouble(name):
    async def method(self, *args):
        await self._trouble()
        result = await getattr(super(ChaoticSite, self), name)(*args)
        await self._trouble()
        return result

    return method


for _name in ("next_person", "swipe", "waiting_chats", "read_chat", "send"):
    setattr(ChaoticSite, _name, with_trouble(_name))


@pytest.mark.parametrize("seed", range(150))
async def test_nothing_is_lost_repeated_or_answered_that_should_not_be(tmp_path, seed):
    dice = random.Random(seed)
    store = Store(f"sqlite+aiosqlite:///{tmp_path / 'chaos.db'}")
    await store.open()
    await store.set_mode(Mode.AUTOPILOT)
    names = ("Ann", "Bea", "Cat", "Dee")
    site = ChaoticSite(dice, *(person(n, ("hiking", "coffee")) for n in names))
    await store.set_me(DEMO_ME)

    async def plenty():
        return 100

    engine = Engine(site, OfflineBrain(), store, plenty)

    async def go(steps):
        for _ in range(steps):
            try:
                if not await engine.step() and site.calm:
                    return
            except (SignedOut, TimeoutError):
                pass

    await go(60)
    site.calm = True
    await go(60)

    assert site.deck == []
    assert await store.drafts(DraftState.APPROVED) == []
    waiting_for_human = {c.id for c in await store.handoffs()}
    for chat_id, log in site.chats.items():
        chat = await store.chat(chat_id)
        # Every message has been looked at.
        newest = [m.id for m in log if not m.mine]
        assert chat.seen == (newest[-1] if newest else "opener"), chat_id
        # Whoever asked about a bot got a person, and the copilot stopped writing by itself.
        if chat_id in site.alarmed:
            assert chat_id in waiting_for_human
            asked = next(i for i, m in enumerate(log) if m.text == "Are you a bot?")
            assert sum(m.mine for m in log[asked:]) <= 1  # at most one that was already on its way
    # One message gets one answer at most, and the records match what is on the site.
    answered = [(d.chat_id, d.reply_to) for d in await store.drafts(DraftState.SENT)]
    assert len(answered) == len(set(answered))
    totals = await store.totals()
    assert totals.get("sent", 0) == sum(m.mine for log in site.chats.values() for m in log)
    assert totals["like"] == len(names)
    await store.close()
