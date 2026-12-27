import asyncio
from collections.abc import AsyncIterator


class Changes:
    """Tells every open dashboard that there is something new to fetch."""

    def __init__(self) -> None:
        self._listeners: set[asyncio.Queue[bool]] = set()

    def announce(self) -> None:
        for queue in self._listeners:
            if queue.empty():  # one pending nudge is enough
                queue.put_nowait(True)

    def close(self) -> None:
        """End all streams. An open one would keep the server from shutting down."""
        for queue in self._listeners:
            queue.put_nowait(False)

    async def stream(self) -> AsyncIterator[str]:
        queue: asyncio.Queue[bool] = asyncio.Queue()
        self._listeners.add(queue)
        try:
            yield "data: change\n\n"
            while True:
                try:
                    async with asyncio.timeout(15):
                        if not await queue.get():
                            return
                    yield "data: change\n\n"
                except TimeoutError:
                    yield ": still here\n\n"
        finally:
            self._listeners.discard(queue)
