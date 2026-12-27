"""The HTTP side: accounts, the dashboard and the Stripe webhook."""

from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Any, Literal, Self

from fastapi import Cookie, Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field, StringConstraints, model_validator

from .accounts import SESSION_DAYS, Accounts, EmailTaken, TooManyAttempts, User
from .billing import BadWebhook, Billing
from .billing_plans import SWIPES_PER_DAY, Plan
from .config import Settings
from .domain import Actor, Handoff, LookingFor, Me, Mode
from .store import ChatRow, Draft, DraftState, Event
from .workspaces import TooBusy, Workspace, Workspaces

STATIC = Path(__file__).with_name("static")
COOKIE = "copilot_session"
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Email = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, to_lower=True, max_length=200, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$"
    ),
]


class Credentials(BaseModel):
    email: Email
    password: str = Field(min_length=8, max_length=200)


class Criteria(BaseModel):
    age_from: int = Field(default=18, ge=18, le=120)
    age_to: int = Field(default=120, ge=18, le=120)
    cities: tuple[Short, ...] = Field(default=(), max_length=20)
    wants: tuple[Short, ...] = Field(default=(), max_length=10)
    dealbreakers: tuple[Short, ...] = Field(default=(), max_length=10)

    @model_validator(mode="after")
    def ages_in_order(self) -> Self:
        if self.age_from > self.age_to:
            raise ValueError("The youngest age is above the oldest")
        return self


class Profile(BaseModel):
    name: Short
    age: int = Field(ge=18, le=120)
    city: Short
    job: Short
    interests: tuple[Short, ...] = Field(min_length=1, max_length=20)
    facts: dict[Text, Text] = Field(default_factory=dict, max_length=100)
    looking_for: Criteria = Criteria()


class ModeChange(BaseModel):
    mode: Mode


class DraftDecision(BaseModel):
    action: Literal["approve", "reject"]
    text: Text | None = Field(default=None, description="Edited text to send instead")


class HandoffDecision(BaseModel):
    action: Literal["reply", "answer", "not_scam", "dismiss"]
    text: Text | None = None
    give_back: bool = Field(default=False, description="Let the copilot carry on after a reply")


def same_site(sec_fetch_site: Annotated[str, Header()] = "same-origin") -> None:
    """Browsers say where a request comes from. Other sites may not press buttons here."""
    if sec_fetch_site not in ("same-origin", "none"):
        raise HTTPException(403, "Requests from other sites are not accepted")


def create_dashboard(
    settings: Settings, accounts: Accounts, workspaces: Workspaces, billing: Billing | None
) -> FastAPI:
    app = FastAPI(title="AI dating copilot", docs_url=None, redoc_url=None, openapi_url=None)
    guard = [Depends(same_site)]

    async def signed_in(copilot_session: Annotated[str, Cookie()] = "") -> User:
        user = await accounts.by_token(copilot_session)
        if user is None:
            raise HTTPException(401, "Please log in")
        return user

    Signed = Annotated[User, Depends(signed_in)]

    async def workspace(user: Signed) -> Workspace:
        return await workspaces.of(user.id)

    Mine = Annotated[Workspace, Depends(workspace)]

    async def changed(
        mine: Workspace, title: str, detail: str = "", kind: str = "decision"
    ) -> None:
        await mine.store.add(Event(kind, title, detail, actor=Actor.PERSON))
        mine.engine.wake()
        mine.changes.announce()

    async def welcome(user: User, response: Response) -> None:
        response.set_cookie(
            COOKIE,
            await accounts.start_session(user),
            max_age=SESSION_DAYS * 86400,
            httponly=True,
            samesite="lax",
            secure=settings.public_url.startswith("https://"),
        )

    @app.get("/")
    async def page() -> FileResponse:
        headers = {"X-Frame-Options": "DENY", "Cache-Control": "no-cache"}
        return FileResponse(STATIC / "index.html", headers=headers)

    @app.get("/health")
    async def health() -> dict[str, bool]:
        return {"ok": True}

    # Accounts

    @app.get("/api/signup")
    async def signup_open() -> bool:
        return settings.signup

    @app.post("/api/signup", status_code=204, dependencies=guard)
    async def sign_up(form: Credentials, response: Response) -> None:
        if not settings.signup:
            raise HTTPException(403, "New accounts are created by the owner of this server")
        try:
            user = await accounts.register(form.email, form.password)
        except EmailTaken as error:
            raise HTTPException(409, "There is already an account with this email") from error
        await welcome(user, response)

    @app.post("/api/login", status_code=204, dependencies=guard)
    async def log_in(form: Credentials, request: Request, response: Response) -> None:
        address = request.client.host if request.client else ""
        try:
            user = await accounts.log_in(form.email, form.password, address)
        except TooManyAttempts as error:
            raise HTTPException(429, "Too many attempts. Try again in five minutes.") from error
        if user is None:
            raise HTTPException(403, "Wrong email or password")
        await welcome(user, response)

    @app.post("/api/logout", status_code=204, dependencies=guard)
    async def log_out(response: Response, copilot_session: Annotated[str, Cookie()] = "") -> None:
        await accounts.end_session(copilot_session)
        response.delete_cookie(COOKIE)

    @app.put("/api/me", status_code=204, dependencies=guard)
    async def introduce(mine: Mine, form: Profile) -> None:
        fields = form.model_dump()
        fields["looking_for"] = LookingFor(**fields["looking_for"])
        await mine.store.set_me(Me(**fields))
        await changed(mine, "Updated the profile")

    # Billing

    @app.post("/api/billing", dependencies=guard)
    async def billing_page(user: Signed) -> dict[str, str]:
        """Where to go: to pay, or to manage what is already paid for."""
        if billing is None:
            raise HTTPException(404, "Billing is not set up on this server")
        if user.plan == Plan.PRO and user.customer:
            return {"url": await billing.portal(user.customer)}
        return {"url": await billing.checkout(user)}

    @app.post("/webhooks/stripe", status_code=204)
    async def stripe_webhook(
        request: Request, stripe_signature: Annotated[str, Header()] = ""
    ) -> None:
        if billing is None:
            raise HTTPException(404, "Billing is not set up on this server")
        try:
            user_id = await billing.handle_webhook(await request.body(), stripe_signature)
        except BadWebhook as error:
            raise HTTPException(400, "Bad signature") from error
        if user_id is not None:
            mine = await workspaces.of(user_id)
            mine.engine.wake()
            mine.changes.announce()

    # Dashboard

    @app.get("/api/state")
    async def state(user: Signed, mine: Mine) -> dict[str, Any]:
        drafts = []
        for draft in await mine.store.drafts(DraftState.WAITING):
            chat = await mine.store.chat(draft.chat_id)
            assert chat is not None
            drafts.append(
                {"id": draft.id, "name": chat.name, "text": draft.text, "reason": draft.reason}
            )
        busy = {str(d["name"]) for d in drafts}
        return {
            "running": mine.engine.running,
            "activity": mine.engine.activity if mine.engine.running else "Paused",
            "why": mine.engine.why if mine.engine.running else "",
            "mode": await mine.store.mode(),
            "chats": [
                {"name": c.name, "last": c.last, "status": _status(c, busy)}
                for c in await mine.store.talks()
            ],
            "me": asdict(me) if (me := await mine.store.me()) else None,
            "account": {
                "email": user.email,
                "plan": user.plan,
                "billing": billing is not None,
                "swipes": await mine.store.swipes_today(),
                "limit": SWIPES_PER_DAY[Plan(user.plan)],
            },
            "drafts": drafts,
            "handoffs": [
                {"chat_id": c.id, "name": c.name, "kind": c.handoff, "quote": c.quote}
                for c in await mine.store.handoffs()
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
                for e in await mine.store.events()
            ],
            "totals": await mine.store.totals(),
        }

    @app.get("/api/changes")
    async def stream(mine: Mine) -> StreamingResponse:
        return StreamingResponse(mine.changes.stream(), media_type="text/event-stream")

    @app.post("/api/start", status_code=204, dependencies=guard)
    async def start(mine: Mine) -> None:
        if await mine.store.me() is None:
            raise HTTPException(422, "Introduce yourself first")
        try:
            await workspaces.start(mine)
        except TooBusy as error:
            raise HTTPException(503, "The server is full, please try later") from error
        await changed(mine, "Started the copilot")

    @app.post("/api/pause", status_code=204, dependencies=guard)
    async def pause(mine: Mine) -> None:
        await mine.pause()
        await changed(mine, "Paused the copilot")

    @app.put("/api/mode", status_code=204, dependencies=guard)
    async def set_mode(mine: Mine, change: ModeChange) -> None:
        if change.mode is await mine.store.mode():
            return
        await mine.store.set_mode(change.mode)
        autopilot = change.mode is Mode.AUTOPILOT
        await changed(
            mine, "Switched to autopilot" if autopilot else "Switched to approving messages"
        )

    @app.post("/api/drafts/{draft_id}", status_code=204, dependencies=guard)
    async def decide(mine: Mine, draft_id: int, decision: DraftDecision) -> None:
        draft = await mine.store.draft(draft_id)
        chat = await mine.store.chat(draft.chat_id) if draft else None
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
        if not await mine.store.move_draft(draft_id, DraftState.WAITING, state, **more):
            raise HTTPException(409, "This draft is no longer waiting")
        await changed(mine, title)

    @app.post("/api/handoffs/{chat_id}", status_code=204, dependencies=guard)
    async def resolve(mine: Mine, chat_id: str, decision: HandoffDecision) -> None:
        chat = await mine.store.chat(chat_id)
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
                await mine.store.set_fact(chat.topic, text)
                await mine.store.update_chat(chat_id, revisit=True, **back_to_copilot)
                await changed(mine, f"Told the copilot what to answer {chat.name}", text)
            case "not_scam":
                await mine.store.update_chat(chat_id, revisit=True, trusted=True, **back_to_copilot)
                await changed(mine, f"Said that {chat.name} is not a scammer")
            case "reply":
                state = DraftState.APPROVED
                await mine.store.add(
                    Draft(chat_id, chat.seen, text, "", Actor.PERSON, marked=False, state=state)
                )
                after = back_to_copilot if decision.give_back else {"needs_human": False}
                await mine.store.update_chat(chat_id, **after)
                more = ", then gave the chat back" if decision.give_back else ""
                await changed(mine, f"Answered {chat.name}{more}", text)
            case "dismiss":
                await mine.store.update_chat(chat_id, needs_human=False)
                stopped = chat.handoff == Handoff.SCAM
                await changed(
                    mine, f"{'Stopped' if stopped else 'Ignored'} the chat with {chat.name}"
                )

    return app


def _status(chat: ChatRow, with_draft: set[str]) -> str:
    if chat.needs_human:
        return "Needs you"
    if chat.handoff:
        return "Stopped" if chat.handoff == Handoff.SCAM else "You are talking"
    return "Reply ready" if chat.name in with_draft else "Copilot is talking"
