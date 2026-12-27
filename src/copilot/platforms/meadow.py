"""Adapter for Meadow, the demo dating site in this repository."""

import time
from collections.abc import Awaitable, Sequence

from playwright.async_api import Locator, Page, expect
from playwright.async_api import TimeoutError as PlaywrightTimeout

from ..domain import Message, Person
from ..human import Human
from .base import Overtaken, SignedOut

LIST_EVERY = 6.0  # seconds between looks at the chat list when nothing points there


class MeadowPlatform:
    def __init__(self, page: Page, human: Human, url: str, email: str, password: str) -> None:
        self._page, self._human = page, human
        self._url, self._email, self._password = url, email, password
        # The tab badge misses two things: new matches, and messages that arrive while their chat
        # is open, because the site marks those as read at once. So we also compare the list with
        # what we have read, right after leaving a chat and every few seconds.
        self._list_due = 0.0
        self._last_read: dict[str, str] = {}
        page.set_default_timeout(8000)

    async def sign_in(self) -> None:
        self._list_due = 0.0
        find = self._page.get_by_test_id
        if not self._page.url.startswith(self._url):
            await self._page.goto(self._url)
        await find("login").or_(find("tab-discover")).first.wait_for()
        if await find("login").count():
            await self._human.type(find("email"), self._email)
            await self._human.type(find("password"), self._password)
            await self._human.click(find("log-in"))
            await find("tab-discover").wait_for()

    async def next_person(self) -> Person | None:
        await self._open_tab("discover")
        find = self._page.get_by_test_id
        card = find("card")
        await card.or_(find("deck-empty")).first.wait_for()
        if not await card.count():
            return None
        return Person(
            id=await card.get_attribute("data-id") or "",
            name=await find("name").inner_text(),
            age=int(await find("age").inner_text()),
            city=await find("city").inner_text(),
            job=await find("job").inner_text(),
            bio=await find("bio").inner_text(),
            interests=tuple(await find("interest").all_inner_texts()),
        )

    async def swipe(self, person: Person, like: bool) -> bool:
        await self._settle()
        await self._human.read(person.bio)
        find = self._page.get_by_test_id
        card = self._page.locator(f'[data-testid="card"][data-id="{person.id}"]')
        await self._human.click(find("like" if like else "pass"))
        await expect(card).to_have_count(0)
        await self._check_session()
        match = await self._page.get_by_text("It is a match!").count() > 0
        if match:
            self._list_due = 0.0
        return match

    async def waiting_chats(self) -> Sequence[str]:
        await self._settle()
        badge = self._page.get_by_test_id("tab-chats").locator(".badge")
        if time.monotonic() < self._list_due and not await badge.count():
            return []
        await self._open_tab("chats")
        self._list_due = time.monotonic() + LIST_EVERY
        rows = self._page.locator('[data-testid="chat-row"]')
        found = []
        for row in await rows.all():
            unread = await row.get_attribute("data-unread") == "true"
            unopened = await row.get_attribute("data-empty") == "true"
            chat_id = await row.get_attribute("data-chat") or ""
            if unread or unopened or await self._missed(chat_id, row):
                found.append(chat_id)
        return found

    async def _missed(self, chat_id: str, row: Locator) -> bool:
        last = row.get_by_test_id("last")
        if await last.get_attribute("data-author") == "me":
            return False
        return await last.inner_text() != self._last_read.get(chat_id)

    async def read_chat(self, chat_id: str) -> Sequence[Message]:
        await self._open_chat(chat_id)
        messages = [
            Message(
                id=await item.get_attribute("data-id") or "",
                mine=await item.get_attribute("data-author") == "me",
                text=await item.get_by_test_id("text").inner_text(),
            )
            for item in await self._page.get_by_test_id("message").all()
        ]
        last = messages[-1] if messages else None
        if last and not last.mine and self._last_read.get(chat_id) != last.text:
            await self._human.read(last.text)
        self._last_read[chat_id] = last.text if last else ""
        return messages

    async def send(self, chat_id: str, text: str, by_ai: bool, reply_to: str | None) -> None:
        await self._open_chat(chat_id)
        find = self._page.get_by_test_id
        mine = self._page.locator('[data-testid="message"][data-author="me"]')
        before = await mine.count()
        # First, so that anyone watching sees from the start who is writing.
        if await find("mark-ai").is_checked() != by_ai:
            await self._human.click(find("mark-ai"))
        await self._human.type(find("message-box"), text)
        await self._human.pause(0.2, 0.5)
        if reply_to is not None and await self._newest_incoming() not in (reply_to, None):
            await find("message-box").fill("")
            raise Overtaken
        await self._human.click(find("send"))
        # Only a message that shows up in the chat counts as sent.
        try:
            await expect(mine).to_have_count(before + 1)
        except AssertionError:
            await self._check_session()
            raise

    async def _newest_incoming(self) -> str | None:
        theirs = self._page.locator('[data-testid="message"][data-author="them"]')
        return await theirs.last.get_attribute("data-id") if await theirs.count() else None

    async def _open_chat(self, chat_id: str) -> None:
        log = self._page.locator(f'[data-testid="log"][data-chat-id="{chat_id}"]')
        await self._settle()
        self._list_due = 0.0
        if not await log.count():
            await self._open_tab("chats")
            if await self._page.get_by_test_id("back").count():
                await self._human.click(self._page.get_by_test_id("back"))
            await self._human.click(self._page.locator(f'[data-chat="{chat_id}"]'))
            await self._wait(log.wait_for())

    async def _open_tab(self, name: str) -> None:
        await self._settle()
        tab = self._page.get_by_test_id(f"tab-{name}")
        in_chat = await self._page.get_by_test_id("back").count()
        if await tab.get_attribute("aria-current") != "page" or in_chat:
            await self._human.click(tab)
        await self._check_session()

    async def _settle(self) -> None:
        """Close whatever the site has popped up. Pop-ups can queue up behind each other."""
        dismiss = self._page.get_by_test_id("dismiss")
        while await dismiss.count():
            await self._human.pause(0.5, 0.9)
            await self._human.click(dismiss)
        await self._check_session()

    async def _check_session(self) -> None:
        if await self._page.get_by_test_id("login").count():
            raise SignedOut

    async def _wait(self, condition: Awaitable[None]) -> None:
        try:
            await condition
        except PlaywrightTimeout:
            await self._check_session()
            raise
