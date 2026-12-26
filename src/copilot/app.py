"""Starts the browser, the engine and the dashboard together."""

import asyncio
import contextlib
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

import uvicorn
from fastapi import FastAPI
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page, ViewportSize, async_playwright

from .api import Changes, create_dashboard
from .brain import Brain, OfflineBrain
from .config import DEMO_ME, Settings
from .engine import Engine
from .human import Human
from .platforms.meadow import MeadowPlatform
from .store import Store


class Server(uvicorn.Server):
    """Leaves Ctrl+C to the program, which has a browser and a database to close as well."""

    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield


@asynccontextmanager
async def serving(app: FastAPI, host: str, port: int) -> AsyncIterator[None]:
    server = Server(uvicorn.Config(app, host=host, port=port, log_level="warning", lifespan="off"))
    task = asyncio.create_task(server.serve())
    while not server.started:
        if task.done():
            task.result()
            raise RuntimeError(f"Could not listen on {host}:{port}")
        await asyncio.sleep(0.02)
    try:
        yield
    finally:
        server.should_exit = server.force_exit = True
        await task


@dataclass
class Copilot:
    engine: Engine
    store: Store
    platform: MeadowPlatform
    page: Page


@asynccontextmanager
async def running_copilot(
    settings: Settings, brain: Brain | None = None, video_dir: str | None = None
) -> AsyncIterator[Copilot]:
    store, changes = Store(settings.database), Changes()
    await store.open()
    width, height = 640, 800
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=settings.headless, handle_sigint=False)
        context = await browser.new_context(
            viewport=ViewportSize(width=width, height=height),
            record_video_dir=video_dir,
            record_video_size={"width": width, "height": height},
        )
        page = await context.new_page()
        human = Human(page, settings.speed)
        platform = MeadowPlatform(
            page, human, settings.site_url, settings.site_email, settings.site_password
        )
        engine = Engine(
            platform,
            brain or OfflineBrain(),
            store,
            DEMO_ME,
            settings.swipes_per_run,
            changes.announce,
        )
        dashboard = create_dashboard(engine, store, DEMO_ME, changes)
        async with serving(dashboard, settings.host, settings.port):
            await platform.sign_in()
            loop = asyncio.create_task(engine.run())
            try:
                yield Copilot(engine, store, platform, page)
            finally:
                changes.close()
                loop.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await loop
                # After Ctrl+C the browser may be gone before we get here.
                with contextlib.suppress(PlaywrightError):
                    await context.close()
                    await browser.close()
                await store.close()
