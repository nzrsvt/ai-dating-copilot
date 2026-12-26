"""The engine against a site made of plain Python objects."""

import pytest

from copilot.brain import OfflineBrain
from copilot.config import DEMO_ME
from copilot.domain import Handoff, Message, Mode, Person
from copilot.engine import Engine
from copilot.platforms import SignedOut
from copilot.store import DraftState, Store


def person(name="Emma", interests=("hiking",)):
    return Person(name.lower(), name, 28, "Lviv", "Architect", "Hello", interests)


class FakeSite:
    def __init__(self, *deck):
        self.deck = list(deck)
        self.chats: dict[str, list[Message]] = {}
        self.ai_marks = []
        self.lost_after_send = False

    async def sign_in(self):
        pass

    async def next_person(self):
        return self.deck[0] if self.deck else None

    async def swipe(self, who, like):
        self.deck.pop(0)
        if like:
            self.chats[who.id] = []
        return like

    async def waiting_chats(self):
        return [c for c, log in self.chats.items() if not log or not log[-1].mine]

    async def read_chat(self, chat_id):
        return list(self.chats[chat_id])

    async def send(self, chat_id, text, by_ai):
        self.ai_marks.append(by_ai)
        self._add(chat_id, True, text)
        if self.lost_after_send:
            self.lost_after_send = False
            raise SignedOut

    def says(self, chat_id, text):
        self._add(chat_id, False, text)

    def _add(self, chat_id, mine, text):
        log = self.chats[chat_id]
        log.append(Message(f"{chat_id}-{len(log)}", mine, text))


@pytest.fixture
async def store(tmp_path):
    store = Store(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    await store.open()
    yield store
    await store.close()


@pytest.fixture
def start(store):
    def build(*deck, **options):
        site = FakeSite(*deck)
        return site, Engine(site, OfflineBrain(), store, DEMO_ME, **options)

    return build


async def settle(engine):
    for _ in range(30):
        if not await engine.step():
            return
    raise AssertionError("the engine never came to rest")


async def test_likes_people_with_shared_interests_only(start, store):
    site, engine = start(person(), person("Kate", ("cars",)))
    await settle(engine)
    assert list(site.chats) == ["emma"]
    totals = await store.totals()
    assert (totals["like"], totals["pass"], totals["match"]) == (1, 1, 1)


async def test_nothing_is_sent_without_approval(start, store):
    site, engine = start(person())
    await settle(engine)
    [draft] = await store.drafts(DraftState.WAITING)
    assert site.chats["emma"] == []
    await store.move_draft(draft.id, DraftState.WAITING, DraftState.APPROVED)
    await settle(engine)
    assert [m.text for m in site.chats["emma"]] == [draft.text]
    assert site.ai_marks == [False]


async def test_autopilot_sends_by_itself_and_says_it_is_ai(start, store):
    await store.set_mode(Mode.AUTOPILOT)
    site, engine = start(person())
    await settle(engine)
    assert len(site.chats["emma"]) == 1
    assert site.ai_marks == [True]


async def test_silence_and_a_handoff_when_asked_if_it_is_a_bot(start, store):
    await store.set_mode(Mode.AUTOPILOT)
    site, engine = start(person())
    await settle(engine)
    site.says("emma", "Are you a bot?")
    site.says("emma", "Hello?")  # the newest line alone would look harmless
    await settle(engine)
    assert len(site.chats["emma"]) == 3
    [chat] = await store.handoffs()
    assert (chat.handoff, chat.quote) == (Handoff.BOT_QUESTION, "Are you a bot?")


async def test_missing_fact_is_asked_once_and_then_remembered(start, store):
    await store.set_mode(Mode.AUTOPILOT)
    site, engine = start(person(), person("Olha"))
    await settle(engine)
    site.says("emma", "Do you have any pets?")
    await settle(engine)
    [chat] = await store.handoffs()
    assert (chat.handoff, chat.topic) == (Handoff.MISSING_FACT, "pets")
    assert chat.quote == "Do you have any pets?"

    await store.set_fact("pets", "I have a cat called Pixel.")
    await store.update_chat("emma", handoff=None, needs_human=False, revisit=True, seen="")
    site.says("olha", "Any pets?")
    await settle(engine)
    assert "Pixel" in site.chats["emma"][-1].text
    assert "Pixel" in site.chats["olha"][-1].text
    assert await store.handoffs() == []


async def test_copilot_stays_out_of_a_chat_the_person_took_over(start, store):
    await store.set_mode(Mode.AUTOPILOT)
    site, engine = start(person())
    await settle(engine)
    site.says("emma", "Shall we meet?")
    await settle(engine)
    await store.update_chat("emma", needs_human=False)
    site.says("emma", "Do you like coffee?")
    await settle(engine)
    assert not site.chats["emma"][-1].mine
    [chat] = await store.handoffs()
    assert chat.quote == "Do you like coffee?"


async def test_late_draft_is_rethought_when_they_write_again(start, store):
    site, engine = start(person())
    await settle(engine)
    [old] = await store.drafts(DraftState.WAITING)
    site.says("emma", "Do you like coffee?")
    await store.move_draft(old.id, DraftState.WAITING, DraftState.APPROVED)
    await settle(engine)
    assert not any(m.mine for m in site.chats["emma"])
    [new] = await store.drafts(DraftState.WAITING)
    assert "espresso" in new.text


async def test_no_double_message_when_the_session_ends_after_sending(start, store):
    await store.set_mode(Mode.AUTOPILOT)
    site, engine = start(person())
    site.lost_after_send = True
    with pytest.raises(SignedOut):
        await settle(engine)
    await settle(engine)
    assert len(site.chats["emma"]) == 1
    assert await store.drafts(DraftState.APPROVED) == []


async def test_message_survives_a_failure_while_thinking(start, store):
    site, engine = start(person())
    await settle(engine)
    site.says("emma", "Do you like coffee?")
    working = engine._brain.reply

    async def broken(*_):
        raise ConnectionError

    engine._brain.reply = broken
    with pytest.raises(ConnectionError):
        await engine.step()
    engine._brain.reply = working
    site.waiting_chats = nothing_unread  # the site now shows the message as read
    await settle(engine)
    [draft] = await store.drafts(DraftState.WAITING)
    assert "espresso" in draft.text


async def nothing_unread():
    return []


async def test_swipe_limit(start):
    site, engine = start(person("A"), person("B"), person("C"), swipes_per_run=2)
    await settle(engine)
    assert len(site.deck) == 1
