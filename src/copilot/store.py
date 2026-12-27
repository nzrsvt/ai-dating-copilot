import json
from collections.abc import Sequence
from dataclasses import asdict, replace
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import ForeignKey, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, MappedAsDataclass, mapped_column

from .domain import Actor, LookingFor, Me, Mode, Person


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


class DraftState(StrEnum):
    WAITING = "waiting"  # for a person
    APPROVED = "approved"  # to be typed into the site
    SENT = "sent"
    DROPPED = "dropped"  # rejected, or overtaken by a newer message


class Base(MappedAsDataclass, DeclarativeBase):
    pass


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(primary_key=True)
    value: Mapped[str]


class ChatRow(Base):
    __tablename__ = "chats"
    id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    age: Mapped[int]
    city: Mapped[str]
    job: Mapped[str]
    bio: Mapped[str]
    interests: Mapped[str]
    # While a handoff is set, the chat belongs to the person and the copilot does not write.
    handoff: Mapped[str | None] = mapped_column(default=None)
    quote: Mapped[str] = mapped_column(default="")
    last: Mapped[str] = mapped_column(default="")  # newest message, for the overview
    trusted: Mapped[bool] = mapped_column(default=False)  # the person said it is not a scam
    topic: Mapped[str] = mapped_column(default="")  # the fact that is missing
    needs_human: Mapped[bool] = mapped_column(default=False)  # shown in the queue
    revisit: Mapped[bool] = mapped_column(default=False)  # look again even if nothing is unread
    seen: Mapped[str] = mapped_column(default="")  # last incoming message dealt with

    def person(self) -> Person:
        interests = tuple(self.interests.split("|"))
        return Person(self.id, self.name, self.age, self.city, self.job, self.bio, interests)


class Draft(Base):
    __tablename__ = "drafts"
    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    chat_id: Mapped[str] = mapped_column(ForeignKey("chats.id"), index=True)
    reply_to: Mapped[str]
    text: Mapped[str]
    reason: Mapped[str]
    author: Mapped[str]  # who came up with the text
    marked: Mapped[bool]  # shown on the site as written by AI
    state: Mapped[str]


class Fact(Base):
    __tablename__ = "facts"
    topic: Mapped[str] = mapped_column(primary_key=True)
    answer: Mapped[str]


class Event(Base):
    __tablename__ = "events"
    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    kind: Mapped[str]
    title: Mapped[str]
    detail: Mapped[str] = mapped_column(default="")
    actor: Mapped[str] = mapped_column(default=Actor.COPILOT)
    at: Mapped[str] = mapped_column(default_factory=now)


class Store:
    def __init__(self, url: str) -> None:
        self._engine: AsyncEngine = create_async_engine(url)
        self._session = async_sessionmaker(self._engine, expire_on_commit=False)

    async def open(self) -> None:
        async with self._engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    async def close(self) -> None:
        await self._engine.dispose()

    async def add(self, row: Base) -> None:
        async with self._session.begin() as session:
            session.add(row)

    async def mode(self) -> Mode:
        async with self._session() as session:
            row = await session.get(Setting, "mode")
        return Mode(row.value) if row else Mode.DRAFTS

    async def set_mode(self, mode: Mode) -> None:
        """Replies that are ready but not sent yet follow the new mode too."""
        autopilot = mode is Mode.AUTOPILOT
        states = (DraftState.WAITING, DraftState.APPROVED)
        old, new = states if autopilot else states[::-1]
        async with self._session.begin() as session:
            await session.merge(Setting("mode", mode))
            query = update(Draft).where(Draft.state == old, Draft.author == Actor.COPILOT)
            if not autopilot:  # what a person has approved stays approved
                query = query.where(Draft.marked)
            await session.execute(query.values(state=new, marked=autopilot))

    async def me(self) -> Me | None:
        """The person this copilot works for, or None until they have introduced themselves."""
        async with self._session() as session:
            row = await session.get(Setting, "me")
        if row is None:
            return None
        saved = json.loads(row.value)
        limits: dict[str, Any] = {
            k: tuple(v) if isinstance(v, list) else v for k, v in saved["looking_for"].items()
        }
        saved |= {"interests": tuple(saved["interests"]), "looking_for": LookingFor(**limits)}
        return replace(Me(**saved), facts=await self.facts())

    async def set_me(self, me: Me) -> None:
        basics = {k: v for k, v in asdict(me).items() if k != "facts"}
        async with self._session.begin() as session:
            await session.merge(Setting("me", json.dumps(basics, ensure_ascii=False)))
            await session.execute(delete(Fact))
            session.add_all(Fact(topic, answer) for topic, answer in me.facts.items())

    async def running(self) -> bool:
        async with self._session() as session:
            row = await session.get(Setting, "running")
        return row is not None and row.value == "yes"

    async def set_running(self, running: bool) -> None:
        async with self._session.begin() as session:
            await session.merge(Setting("running", "yes" if running else "no"))

    async def swipes_today(self) -> int:
        query = select(func.count()).where(Event.kind.in_(("like", "pass")), Event.at >= now()[:10])
        async with self._session() as session:
            return await session.scalar(query) or 0

    async def facts(self) -> dict[str, str]:
        async with self._session() as session:
            return {f.topic: f.answer for f in await session.scalars(select(Fact))}

    async def set_fact(self, topic: str, answer: str) -> None:
        async with self._session.begin() as session:
            await session.merge(Fact(topic, answer))

    async def add_chat(self, person: Person) -> None:
        async with self._session.begin() as session:
            fields = {k: getattr(person, k) for k in ("id", "name", "age", "city", "job", "bio")}
            await session.merge(ChatRow(**fields, interests="|".join(person.interests)))

    async def chat(self, chat_id: str) -> ChatRow | None:
        async with self._session() as session:
            return await session.get(ChatRow, chat_id)

    async def update_chat(self, chat_id: str, **values: Any) -> None:
        async with self._session.begin() as session:
            await session.execute(update(ChatRow).where(ChatRow.id == chat_id).values(**values))

    async def handoffs(self) -> Sequence[ChatRow]:
        return await self._chats(ChatRow.needs_human)

    async def talks(self) -> Sequence[ChatRow]:
        """Everyone we have a chat with, not just people we have swiped."""
        return await self._chats(ChatRow.seen != "")

    async def to_revisit(self) -> Sequence[ChatRow]:
        return await self._chats(ChatRow.revisit)

    async def _chats(self, flag: Any) -> Sequence[ChatRow]:
        async with self._session() as session:
            return (await session.scalars(select(ChatRow).where(flag))).all()

    async def draft(self, draft_id: int) -> Draft | None:
        async with self._session() as session:
            return await session.get(Draft, draft_id)

    async def drafts(self, state: DraftState) -> Sequence[Draft]:
        async with self._session() as session:
            query = select(Draft).where(Draft.state == state).order_by(Draft.id)
            return (await session.scalars(query)).all()

    async def move_draft(
        self, draft_id: int, old: DraftState, new: DraftState, **more: Any
    ) -> bool:
        """Change state only if nobody else has done so meanwhile."""
        async with self._session.begin() as session:
            query = update(Draft).where(Draft.id == draft_id, Draft.state == old)
            result = await session.execute(query.values(state=new, **more).returning(Draft.id))
            return result.first() is not None

    async def drop_drafts(self, chat_id: str) -> None:
        """Forget our own suggestions. What a person wrote is never dropped."""
        async with self._session.begin() as session:
            open_states = (DraftState.WAITING, DraftState.APPROVED)
            await session.execute(
                update(Draft)
                .where(
                    Draft.chat_id == chat_id,
                    Draft.state.in_(open_states),
                    Draft.author == Actor.COPILOT,
                )
                .values(state=DraftState.DROPPED)
            )

    async def events(self, limit: int = 60) -> Sequence[Event]:
        async with self._session() as session:
            return (
                await session.scalars(select(Event).order_by(Event.id.desc()).limit(limit))
            ).all()

    async def totals(self) -> dict[str, int]:
        async with self._session() as session:
            query = select(Event.kind, func.count()).group_by(Event.kind)
            return {kind: total for kind, total in (await session.execute(query)).all()}


__all__ = ["ChatRow", "Draft", "DraftState", "Event", "Store"]
