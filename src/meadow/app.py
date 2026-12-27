import asyncio
from collections import defaultdict
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Annotated, Any

from fastapi import Cookie, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .world import PASSWORD, World

STATIC = Path(__file__).with_name("static")


class Login(BaseModel):
    email: str
    password: str


class Swipe(BaseModel):
    id: str
    like: bool


class Outgoing(BaseModel):
    text: str = Field(min_length=1, max_length=500)
    ai: bool = False


def create_site(new_world: Callable[[], World] = World) -> FastAPI:
    app = FastAPI(title="Meadow", docs_url=None, redoc_url=None, openapi_url=None)
    worlds: defaultdict[str, World] = defaultdict(new_world)  # by email

    latency = new_world().quirks.latency

    @app.middleware("http")
    async def slow_down(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.url.path.startswith("/api/"):
            await asyncio.sleep(latency)
        return await call_next(request)

    def signed_in(meadow: Annotated[str | None, Cookie()] = None) -> World:
        for world in worlds.values():
            if meadow in world.sessions:
                return world
        raise HTTPException(401, "Please log in")

    MyWorld = Annotated[World, Depends(signed_in)]

    def existing_chat(chat_id: str, world: MyWorld) -> str:
        if chat_id not in world.chats:
            raise HTTPException(404, "No such chat")
        return chat_id

    ChatId = Annotated[str, Depends(existing_chat)]

    @app.get("/")
    async def page() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    @app.post("/api/login", status_code=204)
    async def log_in(form: Login, response: Response) -> None:
        if not form.email.endswith("@meadow.test") or form.password != PASSWORD:
            raise HTTPException(403, "Wrong email or password")
        token = worlds[form.email].log_in()
        response.set_cookie("meadow", token, httponly=True, samesite="strict")

    @app.get("/api/overview")
    async def overview(world: MyWorld) -> dict[str, Any]:
        return world.overview()

    @app.post("/api/swipe")
    async def swipe(world: MyWorld, choice: Swipe) -> dict[str, bool]:
        result = world.swipe(choice.id, choice.like)
        if result is None:
            raise HTTPException(409, "This card is gone")
        world.touch()
        return result

    @app.get("/api/chats/{chat_id}")
    async def read(world: MyWorld, chat_id: ChatId) -> dict[str, Any]:
        return world.open(chat_id)

    @app.post("/api/chats/{chat_id}", status_code=204)
    async def send(world: MyWorld, chat_id: ChatId, message: Outgoing) -> None:
        world.send(chat_id, message.text, message.ai)
        world.touch()

    return app
