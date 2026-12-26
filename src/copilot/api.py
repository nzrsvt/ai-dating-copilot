import asyncio
from collections.abc import AsyncIterator
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field, StringConstraints

from .domain import Actor, Handoff, Me, Mode
from .engine import Engine
from .store import ChatRow, Draft, DraftState, Event, Store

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
    action: Literal["reply", "answer", "not_scam", "dismiss"]
    text: Text | None = None
    give_back: bool = Field(default=False, description="Let the copilot carry on after a reply")


def create_dashboard(engine: Engine, store: Store, me: Me, changes: Changes) -> FastAPI:
    app = FastAPI(title="AI dating copilot")

    async def changed(title: str, detail: str = "", kind: str = "decision") -> None:
        await store.add(Event(kind, title, detail, actor=Actor.PERSON))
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
        busy = {str(d["name"]) for d in drafts}
        return {
            "running": engine.running,
            "activity": engine.activity if engine.running else "Paused",
            "mode": await store.mode(),
            "chats": [
                {"name": c.name, "last": c.last, "status": _status(c, busy)}
                for c in await store.talks()
            ],
            "me": {**asdict(me), "facts": {**me.facts, **await store.facts()}},
            "drafts": drafts,
            "handoffs": [
                {"chat_id": c.id, "name": c.name, "kind": c.handoff, "quote": c.quote}
                for c in await store.handoffs()
            ],
            "events": [
                {
                    "id": e.id,
                    "at": e.at,
                    "kind": e.kind,
                    "actor": e.actor,
                    "title": e.title,
                    "detail": e.detail,
                }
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
        await changed("Started the copilot")

    @app.post("/api/pause", status_code=204)
    async def pause() -> None:
        engine.pause()
        await changed("Paused the copilot")

    @app.put("/api/mode", status_code=204)
    async def set_mode(change: ModeChange) -> None:
        if change.mode is await store.mode():
            return
        await store.set_mode(change.mode)
        autopilot = change.mode is Mode.AUTOPILOT
        await changed("Switched to autopilot" if autopilot else "Switched to approving messages")

    @app.post("/api/drafts/{draft_id}", status_code=204)
    async def decide(draft_id: int, decision: DraftDecision) -> None:
        draft = await store.draft(draft_id)
        chat = await store.chat(draft.chat_id) if draft else None
        if draft is None or chat is None:
            raise HTTPException(404, "No such draft")
        edited = decision.text is not None and decision.text != draft.text
        if decision.action == "reject":
            state, more, title = DraftState.DROPPED, {}, f"Skipped the reply to {chat.name}"
        elif edited:
            more = {"text": decision.text}
            state, title = DraftState.APPROVED, f"Rewrote and approved the reply to {chat.name}"
        else:
            state, more, title = DraftState.APPROVED, {}, f"Approved the reply to {chat.name}"
        if not await store.move_draft(draft_id, DraftState.WAITING, state, **more):
            raise HTTPException(409, "This draft is no longer waiting")
        await changed(title)

    @app.post("/api/handoffs/{chat_id}", status_code=204)
    async def resolve(chat_id: str, decision: HandoffDecision) -> None:
        chat = await store.chat(chat_id)
        if chat is None or not chat.needs_human:
            raise HTTPException(409, "Nothing is waiting in this chat")
        text = decision.text or ""
        needs = {"answer": Handoff.MISSING_FACT, "not_scam": Handoff.SCAM}.get(decision.action)
        if needs and chat.handoff != needs:
            raise HTTPException(422, "This does not fit the situation")
        if decision.action in ("reply", "answer") and not text:
            raise HTTPException(422, "Text is required")

        back_to_copilot = {"handoff": None, "needs_human": False}
        match decision.action:
            case "answer":
                # Remembered for good, so nobody has to answer the same question twice.
                await store.set_fact(chat.topic, text)
                await store.update_chat(chat_id, revisit=True, **back_to_copilot)
                await changed(f"Told the copilot what to answer {chat.name}", text)
            case "not_scam":
                await store.update_chat(chat_id, revisit=True, trusted=True, **back_to_copilot)
                await changed(f"Said that {chat.name} is not a scammer")
            case "reply":
                state = DraftState.APPROVED
                await store.add(
                    Draft(chat_id, chat.seen, text, "", Actor.PERSON, marked=False, state=state)
                )
                after = back_to_copilot if decision.give_back else {"needs_human": False}
                await store.update_chat(chat_id, **after)
                more = ", then gave the chat back" if decision.give_back else ""
                await changed(f"Answered {chat.name}{more}", text)
            case "dismiss":
                await store.update_chat(chat_id, needs_human=False)
                stopped = chat.handoff == Handoff.SCAM
                await changed(f"{'Stopped' if stopped else 'Ignored'} the chat with {chat.name}")

    return app


def _status(chat: ChatRow, with_draft: set[str]) -> str:
    if chat.needs_human:
        return "Needs you"
    if chat.handoff:
        return "Stopped" if chat.handoff == Handoff.SCAM else "You are talking"
    return "Reply ready" if chat.name in with_draft else "Copilot is talking"


__all__ = ["Changes", "create_dashboard"]
