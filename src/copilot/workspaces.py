"""One workspace per user: their own database, engine and browser session. Nothing is shared."""

import asyncio
import contextlib
from collections.abc import Sequence
from typing import Any

from playwright.async_api import Browser, BrowserContext, Page, Playwright, async_playwright
from playwright.async_api import Error as PlaywrightError

from .accounts import Accounts
from .billing_plans import SWIPES_PER_DAY, Plan
from .brain import Brain
from .changes import Changes
from .config import Settings
from .domain import Message, Person
from .engine import Engine
from .human import Human
from .platforms import SignedOut
from .platforms.meadow import MeadowPlatform
from .store import Store


class TooBusy(Exception):
    """The server has no room for another running copilot."""


class BrowserPool:
    """One browser process for everybody, started on first use, with separate contexts."""

    def __init__(self, headless: bool) -> None:
        self._headless = headless
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._lock = asyncio.Lock()

    async def context(self, **options: Any) -> BrowserContext:
        async with self._lock:
            if self._playwright is None:
                self._playwright = await async_playwright().start()
            if self._browser is None or not self._browser.is_connected():
                self._browser = await self._playwright.chromium.launch(
                    headless=self._headless, handle_sigint=False
                )
        return await self._browser.new_context(**options)

    async def close(self) -> None:
        browser, playwright = self._browser, self._playwright
        self._browser = self._playwright = None
        if browser:
            with contextlib.suppress(PlaywrightError):
                await browser.close()
        if playwright:
            await playwright.stop()


class BrowserSession:
    """The dating site in a browser that is opened when needed and replaced if it dies."""

    WIDTH, HEIGHT = 640, 800

    def __init__(self, pool: BrowserPool, settings: Settings, email: str) -> None:
        self._pool, self._settings, self._email = pool, settings, email
        self._context: BrowserContext | None = None
        self._site: MeadowPlatform | None = None
        self.page: Page | None = None

    def _ready(self) -> MeadowPlatform:
        if self._site is None or self.page is None or self.page.is_closed():
            raise SignedOut
        return self._site

    async def sign_in(self) -> None:
        if self._site is None or self.page is None or self.page.is_closed():
            await self.close()
            self._context = await self._pool.context(
                viewport={"width": self.WIDTH, "height": self.HEIGHT}
            )
            self.page = await self._context.new_page()
            self._site = MeadowPlatform(
                self.page,
                Human(self.page, self._settings.speed),
                self._settings.site_url,
                self._email,
                self._settings.site_password,
            )
        await self._site.sign_in()

    async def next_person(self) -> Person | None:
        return await self._ready().next_person()

    async def swipe(self, person: Person, like: bool) -> bool:
        return await self._ready().swipe(person, like)

    async def waiting_chats(self) -> Sequence[str]:
        return await self._ready().waiting_chats()

    async def read_chat(self, chat_id: str) -> Sequence[Message]:
        return await self._ready().read_chat(chat_id)

    async def send(self, chat_id: str, text: str, by_ai: bool, reply_to: str | None) -> None:
        await self._ready().send(chat_id, text, by_ai, reply_to)

    async def rest(self) -> None:
        """A paused copilot does not need a browser."""
        await self.close()

    async def close(self) -> None:
        context, self._context, self._site, self.page = self._context, None, None, None
        if context:
            with contextlib.suppress(PlaywrightError):  # after Ctrl+C it may be gone already
                await context.close()


class Workspace:
    def __init__(
        self, user_id: int, accounts: Accounts, pool: BrowserPool, brain: Brain, settings: Settings
    ) -> None:
        self._user_id, self._accounts = user_id, accounts
        self.changes = Changes()
        self.store = Store(f"sqlite+aiosqlite:///{settings.data_dir / f'user-{user_id}.db'}")
        self.site = BrowserSession(pool, settings, f"user{user_id}@meadow.test")
        self.engine = Engine(self.site, brain, self.store, self.daily_swipes, self.changes.announce)
        self._loop: asyncio.Task[None] | None = None

    async def daily_swipes(self) -> int:
        user = await self._accounts.get(self._user_id)
        return SWIPES_PER_DAY[Plan(user.plan)] if user else 0

    async def open(self) -> None:
        await self.store.open()

    async def start(self) -> None:
        await self.store.set_running(True)
        if self._loop is None or self._loop.done():
            self._loop = asyncio.create_task(self.engine.run())
        self.engine.start()

    async def pause(self) -> None:
        await self.store.set_running(False)
        self.engine.pause()

    async def close(self) -> None:
        self.changes.close()
        if self._loop:
            self._loop.cancel()
            await asyncio.gather(self._loop, return_exceptions=True)
        await self.site.close()
        await self.store.close()


class Workspaces:
    def __init__(self, accounts: Accounts, brain: Brain, settings: Settings) -> None:
        self._accounts, self._brain, self._settings = accounts, brain, settings
        self._pool = BrowserPool(settings.headless)
        self._open: dict[int, Workspace] = {}
        self._lock = asyncio.Lock()

    async def of(self, user_id: int) -> Workspace:
        async with self._lock:
            if user_id not in self._open:
                workspace = Workspace(
                    user_id, self._accounts, self._pool, self._brain, self._settings
                )
                await workspace.open()
                self._open[user_id] = workspace
            return self._open[user_id]

    async def start(self, workspace: Workspace) -> None:
        async with self._lock:
            others = sum(w.engine.running for w in self._open.values() if w is not workspace)
            if others >= self._settings.max_running:
                raise TooBusy
            await workspace.start()

    async def resume(self) -> None:
        """After a restart, carry on for everyone whose copilot was working."""
        for user in await self._accounts.everyone():
            workspace = await self.of(user.id)
            if await workspace.store.running():
                with contextlib.suppress(TooBusy):
                    await self.start(workspace)

    async def close(self) -> None:
        for workspace in self._open.values():
            await workspace.close()
        await self._pool.close()
