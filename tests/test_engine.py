"""The engine against a site made of plain Python objects."""

import asyncio
from dataclasses import replace

import pytest

from copilot.brain import OfflineBrain
from copilot.domain import DEMO_ME, Actor, Handoff, LookingFor, Message, Mode, Person
from copilot.engine import Engine
from copilot.platforms import Overtaken, SignedOut
from copilot.store import Draft, DraftState, Store


def person(name="Emma", interests=("hiking",)):
    return Person(name.lower(), name, 28, "Lviv", "Architect", "Hello", interests)


class FakeSite:
    def __init__(self, *deck):
        self.deck = list(deck)
        self.chats: dict[str, list[Message]] = {}
        self.ai_marks = []
        self.lost_after_send = False
        self.while_typing = None

    async def sign_in(self):
        pass

    async def rest(self):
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

    async def send(self, chat_id, text, by_ai, reply_to):
        if self.while_typing:
            self.says(chat_id, self.while_typing)
            self.while_typing = None
        theirs = [m.id for m in self.chats[chat_id] if not m.mine]
        if reply_to is not None and theirs and theirs[-1] != reply_to:
            raise Overtaken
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
    await store.set_me(DEMO_ME)
    yield store
    await store.close()


@pytest.fixture
def start(store):
    def build(*deck, daily_swipes=100):
        async def limit():
            return daily_swipes

        site = FakeSite(*deck)
        return site, Engine(site, OfflineBrain(), store, limit)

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
    await store.update_chat("emma", handoff=None, needs_human=False, revisit=True)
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


async def test_session_lost_after_sending_is_neither_repeated_nor_misreported(start, store):
    await store.set_mode(Mode.AUTOPILOT)
    site, engine = start(person())
    site.lost_after_send = True
    with pytest.raises(SignedOut):
        await settle(engine)
    site.says("emma", "Nice to hear from you!")  # she has already replied when we are back
    await settle(engine)
    assert [m.text for m in site.chats["emma"] if m.mine].count(site.chats["emma"][0].text) == 1
    totals = await store.totals()
    assert "stale" not in totals
    assert totals["sent"] == len(site.ai_marks)


async def test_bot_question_asked_while_we_were_typing_is_not_skipped(start, store):
    await store.set_mode(Mode.AUTOPILOT)
    site, engine = start(person())
    site.while_typing = "Wait, are you a bot?"
    await settle(engine)
    assert not any(m.mine for m in site.chats["emma"])
    assert [c.handoff for c in await store.handoffs()] == [Handoff.BOT_QUESTION]


async def test_bot_question_that_slipped_in_right_before_our_message(start, store):
    await store.set_mode(Mode.AUTOPILOT)
    site, engine = start(person())
    await settle(engine)
    site.says("emma", "Are you a bot?")
    site._add("emma", True, "A message that crossed with hers")
    await store.update_chat("emma", revisit=True)
    await settle(engine)
    assert [c.handoff for c in await store.handoffs()] == [Handoff.BOT_QUESTION]


async def test_what_a_person_wrote_is_sent_even_if_they_write_again(start, store):
    await store.set_mode(Mode.AUTOPILOT)
    site, engine = start(person())
    await settle(engine)
    site.says("emma", "Shall we meet?")
    await settle(engine)
    [chat] = await store.handoffs()
    words = Draft("emma", chat.seen, "Saturday!", "", Actor.PERSON, False, DraftState.APPROVED)
    await store.add(words)
    await store.update_chat("emma", needs_human=False)
    site.says("emma", "Or Sunday?")
    await settle(engine)
    assert "Saturday!" in [m.text for m in site.chats["emma"]]
    assert [c.quote for c in await store.handoffs()] == ["Or Sunday?"]


async def test_waiting_drafts_follow_a_change_of_mode(start, store):
    site, engine = start(person())
    await settle(engine)
    await store.set_mode(Mode.AUTOPILOT)
    await settle(engine)
    assert site.ai_marks == [True]


async def test_leaving_autopilot_holds_back_what_is_not_sent_yet(start, store):
    await store.set_mode(Mode.AUTOPILOT)
    site, engine = start(person())
    while not await store.drafts(DraftState.APPROVED):
        await engine.step()
    await store.set_mode(Mode.DRAFTS)
    await settle(engine)
    assert site.chats["emma"] == []
    assert len(await store.drafts(DraftState.WAITING)) == 1


async def test_skipped_reply_is_not_suggested_again(start, store):
    site, engine = start(person())
    await settle(engine)
    [draft] = await store.drafts(DraftState.WAITING)
    await store.move_draft(draft.id, DraftState.WAITING, DraftState.DROPPED)
    await settle(engine)
    assert await store.drafts(DraftState.WAITING) == []


async def test_it_does_not_repeat_itself(start, store):
    await store.set_mode(Mode.AUTOPILOT)
    site, engine = start(person(interests=("hiking", "coffee")))
    await settle(engine)
    for _ in range(4):
        site.says("emma", "Nice.")
        await settle(engine)
    mine = [m.text for m in site.chats["emma"] if m.mine]
    assert len(mine) == len(set(mine)) == 2


async def test_swipe_counts_even_if_the_session_ends_right_after_it(start, store):
    site, engine = start(person(), person("Kate", ("cars",)))
    real = site.swipe

    async def swipe_then_lose(who, like):
        await real(who, like)
        site.swipe = real
        raise SignedOut

    site.swipe = swipe_then_lose
    with pytest.raises(SignedOut):
        await engine.step()
    await settle(engine)
    totals = await store.totals()
    assert (totals["like"], totals["pass"]) == (1, 1)
    assert len(await store.drafts(DraftState.WAITING)) == 1  # the match was found in the chat list


async def test_failed_sign_in_is_retried(start, store):
    site, engine = start(person())
    attempts = []

    async def sign_in():
        attempts.append(1)
        if len(attempts) < 2:
            raise TimeoutError

    async def lost():
        site.waiting_chats = nothing_unread
        raise SignedOut

    site.sign_in, site.waiting_chats = sign_in, lost
    engine.start()
    loop = asyncio.create_task(engine.run(idle=0.01))
    async with asyncio.timeout(5):
        while not (await store.totals()).get("deck"):
            await asyncio.sleep(0.01)
    loop.cancel()
    assert len(attempts) == 2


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


async def test_swipe_limit(start, store):
    site, engine = start(person("A"), person("B"), person("C"), daily_swipes=2)
    await settle(engine)
    assert len(site.deck) == 1
    assert (await store.totals())["limit"] == 1  # said once, not on every look

    _, restarted = start(person("D"), daily_swipes=2)
    await settle(restarted)
    assert (await store.totals())["like"] == 2  # a restart does not reset the day


async def test_a_bigger_plan_lets_it_go_on(start, store):
    site, engine = start(person("A"), person("B"), daily_swipes=1)
    await settle(engine)

    async def more():
        return 10

    engine._daily_swipes = more
    await settle(engine)
    assert site.deck == []


async def test_profile_replaces_old_facts(store):
    await store.set_fact("pets", "A cat")
    assert (await store.me()).facts["pets"] == "A cat"
    await store.set_me(DEMO_ME)
    assert await store.me() == DEMO_ME


async def test_nobody_outside_the_limits_reaches_the_model(start, store):
    limits = LookingFor(age_to=25, cities=("Lviv",))
    await store.set_me(replace(DEMO_ME, looking_for=limits))
    assert (await store.me()).looking_for == limits  # survives storage
    site, engine = start(person())

    async def never(*_):
        raise AssertionError("asked the model")

    engine._brain.judge = never
    await settle(engine)
    assert site.chats == {} and site.deck == []
    assert (await store.events())[-1].detail == "Emma is 28, you set 18 to 25"
