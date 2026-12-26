"""The main loop: look at the site, decide, act, and explain every decision."""

import asyncio
import contextlib
import logging
from collections.abc import Callable

from . import safety
from .brain import Brain
from .domain import Handoff, Me, Mode
from .platforms import DatingPlatform, SignedOut
from .store import ChatRow, Draft, DraftState, Event, Store

log = logging.getLogger(__name__)

HANDOFF_TITLES = {
    Handoff.BOT_QUESTION: "{} asks if you are a bot",
    Handoff.SCAM: "{} looks like a scammer",
    Handoff.MEETING: "{} wants to meet",
    Handoff.CONTACT: "{} wants to swap contacts",
    Handoff.MISSING_FACT: "{} asked something only you know",
}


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
        failures = 0
        while True:
            await self._running.wait()
            self._wake.clear()
            try:
                busy = await self.step()
                failures = 0
            except SignedOut:
                await self._platform.sign_in()
                await self._note("session", "Session ended, signed in again")
                continue
            except Exception as error:
                failures += 1
                log.exception("Step failed")
                await self._note(
                    "error", "Something went wrong, trying again", type(error).__name__
                )
                if failures >= 3:
                    self.pause()
                    await self._note("error", "Paused after three failures in a row")
                busy = False
            if not busy:
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(idle * 2**failures):
                        await self._wake.wait()

    async def step(self) -> bool:
        """Do the most useful single thing. Return False if there was nothing to do."""
        for draft in await self._store.drafts(DraftState.APPROVED):
            await self._send(draft)
            return True
        handled = [await self._handle_chat(c) for c in await self._platform.waiting_chats()]
        if any(handled):
            return True
        for chat in await self._store.to_revisit():
            if await self._handle_chat(chat.id):
                return True
        return await self._swipe()

    async def _swipe(self) -> bool:
        if self._deck_done or self._swipes_left <= 0:
            return False
        person = await self._platform.next_person()
        if person is None:
            self._deck_done = True
            await self._note("deck", "Nobody left to swipe today")
            return False
        verdict = await self._brain.judge(await self._about_me(), person)
        await self._store.add_chat(person)
        match = await self._platform.swipe(person, verdict.like)
        self._swipes_left -= 1
        action = "Liked" if verdict.like else "Passed on"
        await self._note(
            "like" if verdict.like else "pass", f"{action} {person.name}", verdict.reason
        )
        if match:
            await self._note("match", f"Matched with {person.name}")
        return True

    async def _handle_chat(self, chat_id: str) -> bool:
        # Opening a chat marks it as read on the site. If we fail halfway, this flag brings us back.
        await self._store.update_chat(chat_id, revisit=True)
        handled = await self._consider(chat_id)
        await self._store.update_chat(chat_id, revisit=False)
        return handled

    async def _consider(self, chat_id: str) -> bool:
        chat = await self._store.chat(chat_id)
        if chat is None or chat.handoff == Handoff.SCAM:
            return False
        history = await self._platform.read_chat(chat_id)
        incoming = next((m for m in reversed(history) if not m.mine), None)
        marker = incoming.id if incoming else "opener"
        if marker == chat.seen or (history and history[-1].mine):
            return False
        await self._store.drop_drafts(chat_id)
        if chat.handoff:  # the person is handling this one, so just tell them
            assert incoming is not None
            await self._store.update_chat(
                chat_id, quote=incoming.text, seen=marker, needs_human=True
            )
            await self._note("handoff", f"{chat.name} wrote back to you", incoming.text)
            return True

        # Look at everything since our last message, not only at the newest line.
        for message in reversed(history):
            if message.mine:
                break
            if alarm := safety.check(message.text):
                await self._hand_over(chat, alarm.kind, message.text, marker)
                return True

        reply = await self._brain.reply(await self._about_me(), chat.person(), history)
        if reply.missing:
            await self._store.update_chat(chat.id, topic=reply.missing)
            await self._hand_over(chat, Handoff.MISSING_FACT, reply.question, marker)
            return True
        autopilot = await self._store.mode() is Mode.AUTOPILOT
        state = DraftState.APPROVED if autopilot else DraftState.WAITING
        await self._store.add(
            Draft(chat_id, marker, reply.text, reply.reason, by_ai=autopilot, state=state)
        )
        await self._store.update_chat(chat_id, seen=marker)
        if not autopilot:
            await self._note("draft", f"Draft for {chat.name} is ready", reply.reason)
        return True

    async def _hand_over(self, chat: ChatRow, kind: Handoff, quote: str, marker: str) -> None:
        await self._store.update_chat(
            chat.id, handoff=kind, quote=quote, seen=marker, needs_human=True
        )
        await self._note("handoff", HANDOFF_TITLES[kind].format(chat.name), quote)

    async def _send(self, draft: Draft) -> None:
        history = await self._platform.read_chat(draft.chat_id)
        newest = next((m.id for m in reversed(history) if not m.mine), "opener")
        chat = await self._store.chat(draft.chat_id)
        assert chat is not None
        already_sent = bool(history) and history[-1].mine and history[-1].text == draft.text
        if newest != draft.reply_to and not already_sent:
            # They wrote again while the draft was waiting. Think again instead of answering late.
            await self._store.move_draft(draft.id, DraftState.APPROVED, DraftState.DROPPED)
            await self._store.update_chat(chat.id, revisit=True, seen="")
            await self._note("stale", f"{chat.name} wrote again, rethinking the reply")
            return
        if not already_sent:  # true after a crash between sending and saving
            await self._platform.send(draft.chat_id, draft.text, draft.by_ai)
        await self._store.move_draft(draft.id, DraftState.APPROVED, DraftState.SENT)
        await self._note("sent", f"Wrote to {chat.name}", draft.text)

    async def _about_me(self) -> Me:
        me = self._me
        facts = {**me.facts, **await self._store.facts()}
        return Me(me.name, me.age, me.city, me.job, me.interests, facts)

    async def _note(self, kind: str, title: str, detail: str = "") -> None:
        await self._store.add(Event(kind, title, detail))
        self._on_change()
