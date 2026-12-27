"""Starts the accounts, the copilots and the dashboard together."""

import asyncio
import contextlib
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

import uvicorn
from fastapi import FastAPI

from .accounts import Accounts
from .api import create_dashboard
from .billing import Billing
from .brain import Brain, OfflineBrain
from .config import Settings
from .workspaces import Workspaces


class Server(uvicorn.Server):
    """Leaves Ctrl+C to the program, which has a browser and databases to close as well."""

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


@asynccontextmanager
async def opened_accounts(settings: Settings) -> AsyncIterator[Accounts]:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    accounts = Accounts(f"sqlite+aiosqlite:///{settings.data_dir / 'accounts.db'}")
    await accounts.open()
    try:
        yield accounts
    finally:
        await accounts.close()


@dataclass
class Copilot:
    accounts: Accounts
    workspaces: Workspaces


@asynccontextmanager
async def running_copilot(
    settings: Settings, brain: Brain | None = None, billing_url: str | None = None
) -> AsyncIterator[Copilot]:
    async with opened_accounts(settings) as accounts:
        billing = None
        if settings.stripe_secret_key:
            billing = Billing(
                accounts,
                settings.stripe_secret_key,
                settings.stripe_webhook_secret,
                settings.stripe_price,
                settings.public_url,
                billing_url,
            )
        workspaces = Workspaces(accounts, brain or OfflineBrain(), settings)
        dashboard = create_dashboard(settings, accounts, workspaces, billing)
        try:
            async with serving(dashboard, settings.host, settings.port):
                try:
                    await workspaces.resume()
                    yield Copilot(accounts, workspaces)
                finally:
                    await workspaces.close()  # first, because open streams keep the server busy
        finally:
            await workspaces.close()
