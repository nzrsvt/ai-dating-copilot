import asyncio
from collections.abc import AsyncIterator
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field, StringConstraints

from .domain import Handoff, Me, Mode
from .engine import Engine
from .store import Draft, DraftState, Store

STATIC = Path(__file__).with_name("static")
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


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


class ModeChange(BaseModel):
    mode: Mode


class DraftDecision(BaseModel):
    action: Literal["approve", "reject"]
    text: Text | None = Field(default=None, description="Edited text to send instead")


class HandoffDecision(BaseModel):
    action: Literal["reply", "answer", "give_back", "dismiss"]
    text: Text | None = None


def create_dashboard(engine: Engine, store: Store, me: Me, changes: Changes) -> FastAPI:
    app = FastAPI(title="AI dating copilot")

    def changed() -> None:
        engine.wake()
        changes.announce()

    @app.get("/", include_in_schema=False)
    async def page() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    @app.get("/api/state")
    async def state() -> dict[str, Any]:
        drafts = []
        for draft in await store.drafts(DraftState.WAITING):
            chat = await store.chat(draft.chat_id)
            assert chat is not None
            drafts.append(
                {"id": draft.id, "name": chat.name, "text": draft.text, "reason": draft.reason}
            )
        return {
            "running": engine.running,
            "mode": await store.mode(),
            "me": {**asdict(me), "facts": {**me.facts, **await store.facts()}},
            "drafts": drafts,
            "handoffs": [
                {"chat_id": c.id, "name": c.name, "kind": c.handoff, "quote": c.quote}
                for c in await store.handoffs()
            ],
            "events": [
                {"id": e.id, "at": e.at, "kind": e.kind, "title": e.title, "detail": e.detail}
                for e in await store.events()
            ],
            "totals": await store.totals(),
        }

    @app.get("/api/changes")
    async def stream() -> StreamingResponse:
        return StreamingResponse(changes.stream(), media_type="text/event-stream")

    @app.post("/api/start", status_code=204)
    async def start() -> None:
        engine.start()
        changed()

    @app.post("/api/pause", status_code=204)
    async def pause() -> None:
        engine.pause()
        changed()

    @app.put("/api/mode", status_code=204)
    async def set_mode(change: ModeChange) -> None:
        await store.set_mode(change.mode)
        changed()

    @app.post("/api/drafts/{draft_id}", status_code=204)
    async def decide(draft_id: int, decision: DraftDecision) -> None:
        if decision.action == "reject":
            done = await store.move_draft(draft_id, DraftState.WAITING, DraftState.DROPPED)
        else:
            edited = {"text": decision.text} if decision.text else {}
            done = await store.move_draft(
                draft_id, DraftState.WAITING, DraftState.APPROVED, **edited
            )
        if not done:
            raise HTTPException(409, "This draft is no longer waiting")
        changed()

    @app.post("/api/handoffs/{chat_id}", status_code=204)
    async def resolve(chat_id: str, decision: HandoffDecision) -> None:
        chat = await store.chat(chat_id)
        if chat is None or not chat.needs_human:
            raise HTTPException(409, "Nothing is waiting in this chat")
        if decision.action in ("reply", "answer") and not decision.text:
            raise HTTPException(422, "Text is required")
        if decision.action == "answer" and chat.handoff != Handoff.MISSING_FACT:
            raise HTTPException(422, "Only a missing fact can be answered")

        update: dict[str, Any] = {"needs_human": False}
        if decision.action == "answer":
            # Remembered for good, so nobody has to answer the same question twice.
            await store.set_fact(chat.topic, decision.text or "")
            update |= {"handoff": None, "revisit": True, "seen": ""}
        elif decision.action == "give_back":
            update |= {"handoff": None}
        elif decision.action == "reply":
            text, reason = decision.text or "", "Written by you"
            await store.add(
                Draft(chat_id, chat.seen, text, reason, by_ai=False, state=DraftState.APPROVED)
            )
        await store.update_chat(chat_id, **update)
        changed()

    return app


__all__ = ["Changes", "create_dashboard"]
