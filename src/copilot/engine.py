"""The main loop: look at the site, decide, act, and explain every decision."""

import asyncio
import contextlib
import logging
from collections.abc import Callable, Sequence

from . import safety
from .brain import Brain
from .domain import Actor, Handoff, Me, Message, Mode, Person, Verdict
from .platforms import DatingPlatform, Overtaken, SignedOut
from .store import ChatRow, Draft, DraftState, Event, Store

log = logging.getLogger(__name__)

HANDOFF_TITLES = {
    Handoff.BOT_QUESTION: "{} asks if you are a bot",
    Handoff.SCAM: "{} looks like a scammer",
    Handoff.MEETING: "{} wants to meet",
    Handoff.CONTACT: "{} wants to swap contacts",
    Handoff.MISSING_FACT: "{} asked something only you know",
}
NOBODY_WROTE = "opener"  # stands in for a message id when we write first


class Engine:
    def __init__(
        self,
        platform: DatingPlatform,
        brain: Brain,
        store: Store,
        me: Me,
        swipes_per_run: int = 20,
        on_change: Callable[[], None] = lambda: None,
    ) -> None:
        self._platform, self._brain, self._store, self._me = platform, brain, store, me
        self._swipes_left = swipes_per_run
        self._on_change = on_change
        self._running = asyncio.Event()
        self._wake = asyncio.Event()
        self._deck_done = False
        self.activity = "Ready"  # shown on the dashboard
        self._swiping: tuple[Person, Verdict] | None = None  # started, outcome not seen yet

    @property
    def running(self) -> bool:
        return self._running.is_set()

    def start(self) -> None:
        self._running.set()

    def pause(self) -> None:
        self._running.clear()

    def wake(self) -> None:
        """Something changed on the human side, so do not wait for the next look."""
        self._wake.set()

    async def run(self, idle: float = 1.0) -> None:
        failures, signed_out = 0, False
        while True:
            await self._running.wait()
            self._wake.clear()
            busy = False
            try:
                if signed_out:
                    await self._platform.sign_in()
                    signed_out = False
                    await self.note("session", "Session ended, signed in again")
                busy = await self.step()
                failures = 0
            except SignedOut:
                signed_out = busy = True
            except Exception as error:
                failures += 1
                log.exception("Step failed")
                name = type(error).__name__
                await self.note("error", "Something went wrong, trying again", name)
                if failures >= 3:
                    self.pause()
                    failures = 0
                    await self.note("error", "Paused after three failures in a row")
            if not busy:
                self._doing("Waiting for replies" if self.running else "Paused")
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(idle * 2**failures):
                        await self._wake.wait()

    async def step(self) -> bool:
        """Do the most useful single thing. Return False if there was nothing to do."""
        for draft in await self._store.drafts(DraftState.APPROVED):
            await self._send(draft)
            return True
        handled = [await self._handle_chat(c) for c in await self._platform.waiting_chats()]
        handled += [await self._handle_chat(c.id) for c in await self._store.to_revisit()]
        return any(handled) or await self._swipe()

    def _doing(self, what: str) -> None:
        self.activity = what
        self._on_change()

    async def note(self, kind: str, title: str, detail: str = "") -> None:
        await self._store.add(Event(kind, title, detail, actor=Actor.COPILOT))
        self._on_change()

    # Swiping

    async def _swipe(self) -> bool:
        if self._deck_done or self._swipes_left <= 0:
            return False
        person = await self._platform.next_person()
        if self._swiping and (person is None or person.id != self._swiping[0].id):
            # The session ended right after the last swipe. The card is gone, so it did count.
            await self._swiped(*self._swiping, match=False)
            return True
        if person is None:
            self._deck_done = True
            await self.note("deck", "Nobody left to swipe today")
            return False
        verdict = await self._brain.judge(await self._about_me(), person)
        await self._store.add_chat(person)
        self._doing(f"{'Liking' if verdict.like else 'Passing on'} {person.name}")
        self._swiping = person, verdict
        await self._swiped(person, verdict, await self._platform.swipe(person, verdict.like))
        return True

    async def _swiped(self, person: Person, verdict: Verdict, match: bool) -> None:
        self._swiping = None
        self._swipes_left -= 1
        kind, action = ("like", "Liked") if verdict.like else ("pass", "Passed on")
        await self.note(kind, f"{action} {person.name}", verdict.reason)
        if match:
            await self.note("match", f"Matched with {person.name}")

    # Reading and thinking

    async def _handle_chat(self, chat_id: str) -> bool:
        chat = await self._store.chat(chat_id)
        if chat is None or chat.handoff == Handoff.SCAM:
            return False
        # Opening a chat marks it as read on the site. If we fail halfway, the flag brings us back.
        await self._store.update_chat(chat_id, revisit=True)
        handled = await self._consider(chat, think_again=chat.revisit)
        await self._store.update_chat(chat_id, revisit=False)
        return handled

    async def _consider(self, chat: ChatRow, think_again: bool) -> bool:
        history = await self._platform.read_chat(chat.id)
        if history:
            await self._store.update_chat(chat.id, last=history[-1].text)
        new = _after(history, chat.seen)
        theirs = [m for m in new if not m.mine]
        marker = _newest_incoming(history)
        if not theirs and marker == chat.seen and not think_again:
            return False

        if theirs:
            await self._store.drop_drafts(chat.id)
        if chat.handoff:  # the person is handling this one, so just tell them
            if not theirs:
                return False
            await self._store.update_chat(
                chat.id, quote=theirs[-1].text, seen=marker, needs_human=True
            )
            await self.note("handoff", f"{chat.name} wrote back to you", theirs[-1].text)
            return True

        # Every new message counts, also one that slipped in just before ours.
        for message in theirs:
            alarm = safety.check(message.text)
            if alarm and not (alarm.kind is Handoff.SCAM and chat.trusted):
                await self._hand_over(chat, alarm.kind, message.text, marker)
                return True
        if history and history[-1].mine:
            await self._store.update_chat(chat.id, seen=marker)
            return False

        self._doing(f"Thinking what to write to {chat.name}")
        me = await self._about_me()
        reply = await self._brain.reply(me, chat.person(), history, chat.trusted)
        if reply.alarm:
            # The rules only know the obvious wording. The model is the second pair of eyes.
            await self._hand_over(chat, reply.alarm, reply.question, marker)
            return True
        if reply.missing:
            await self._store.update_chat(chat.id, topic=reply.missing)
            await self._hand_over(chat, Handoff.MISSING_FACT, reply.question, marker)
            return True
        if not reply.text:
            await self._store.update_chat(chat.id, seen=marker)
            await self.note("quiet", f"Nothing to add in the chat with {chat.name}")
            return True
        autopilot = await self._store.mode() is Mode.AUTOPILOT
        state = DraftState.APPROVED if autopilot else DraftState.WAITING
        await self._store.drop_drafts(chat.id)
        await self._store.add(
            Draft(
                chat.id,
                marker,
                reply.text,
                reply.reason,
                Actor.COPILOT,
                marked=autopilot,
                state=state,
            )
        )
        await self._store.update_chat(chat.id, seen=marker)
        if not autopilot:
            self._doing(f"Reply to {chat.name} waits for you")
            await self.note("draft", f"Prepared a reply to {chat.name}", reply.reason)
        return True

    async def _hand_over(self, chat: ChatRow, kind: Handoff, quote: str, marker: str) -> None:
        await self._store.update_chat(
            chat.id, handoff=kind, quote=quote, seen=marker, needs_human=True
        )
        self._doing(f"Needs you in the chat with {chat.name}")
        await self.note("handoff", HANDOFF_TITLES[kind].format(chat.name), quote)

    async def _about_me(self) -> Me:
        me = self._me
        facts = {**me.facts, **await self._store.facts()}
        return Me(me.name, me.age, me.city, me.job, me.interests, facts)

    # Writing

    async def _send(self, draft: Draft) -> None:
        chat = await self._store.chat(draft.chat_id)
        assert chat is not None
        history = await self._platform.read_chat(draft.chat_id)
        since = _after(history, draft.reply_to)
        # True if we lost the session or crashed between sending and saving.
        already_sent = any(m.mine and m.text == draft.text for m in since)
        by_person = draft.author == Actor.PERSON
        if not already_sent:
            try:
                # What a person wrote is sent as is. Our own reply must fit the newest message.
                if not by_person and any(not m.mine for m in since):
                    raise Overtaken
                expected = None if by_person else _newest_incoming(history)
                self._doing(f"Typing to {chat.name}")
                await self._platform.send(draft.chat_id, draft.text, draft.marked, expected)
            except Overtaken:
                await self._store.move_draft(draft.id, DraftState.APPROVED, DraftState.DROPPED)
                await self._store.update_chat(chat.id, revisit=True)
                await self.note("stale", f"{chat.name} wrote again, rethinking the reply")
                return
        await self._store.move_draft(draft.id, DraftState.APPROVED, DraftState.SENT)
        # They may have written while we were typing, and our message now hides theirs in the list.
        await self._store.update_chat(chat.id, revisit=True, last=draft.text)
        title = (
            f"Typed your message to {chat.name}"
            if by_person
            else f"Wrote to {chat.name}"
            if draft.marked
            else f"Sent the reply you approved to {chat.name}"
        )
        await self.note("sent", title, draft.text)


def _newest_incoming(history: Sequence[Message]) -> str:
    return next((m.id for m in reversed(history) if not m.mine), NOBODY_WROTE)


def _after(history: Sequence[Message], message_id: str) -> Sequence[Message]:
    """Messages that came after the given one. All of them if it is not there."""
    position = next((i for i, m in enumerate(history) if m.id == message_id), -1)
    return history[position + 1 :]
