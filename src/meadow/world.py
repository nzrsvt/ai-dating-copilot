"""State of the site and the behaviour of the people on it. Everything lives in memory."""

import asyncio
import json
import secrets
import time
from dataclasses import asdict, dataclass, field
from itertools import count
from pathlib import Path
from typing import Any

PERSONAS: list[dict[str, Any]] = json.loads(
    Path(__file__).with_name("personas.json").read_text(encoding="utf-8")
)
PUBLIC = ("id", "name", "age", "city", "job", "bio", "interests", "look")
EMAIL, PASSWORD = "demo@meadow.test", "meadow-demo"


@dataclass
class Quirks:
    """Things that make real sites awkward to automate."""

    offer_every: int = 3  # swipes between "go premium" pop-ups, 0 to disable
    session_actions: int = 9  # the first session ends after this many actions, 0 to disable
    latency: float = 0.25  # seconds added to every request


@dataclass
class Message:
    id: str
    author: str  # "me" or "them"
    text: str
    ai: bool = False
    at: float = field(default_factory=time.time)


@dataclass
class Chat:
    persona: dict[str, Any]
    messages: list[Message] = field(default_factory=list)
    script: list[str] = field(default_factory=list)
    unread: bool = False
    typing: bool = False


class World:
    def __init__(self, quirks: Quirks | None = None, reply_delay: float = 1.5) -> None:
        self.quirks = quirks or Quirks()
        self.reply_delay = reply_delay
        self.sessions: set[str] = set()
        self.deck = list(PERSONAS)
        self.chats: dict[str, Chat] = {}
        self.swipes = 0
        self.actions = 0
        self._expired_once = False
        self._ids = count(1)
        self._tasks: set[asyncio.Task[None]] = set()

    def log_in(self, email: str, password: str) -> str | None:
        if (email, password) != (EMAIL, PASSWORD):
            return None
        token = secrets.token_urlsafe(16)
        self.sessions.add(token)
        return token

    def touch(self) -> None:
        """Count an action, and end the session once to see whether clients cope."""
        self.actions += 1
        limit = self.quirks.session_actions
        if limit and self.actions >= limit and not self._expired_once:
            self._expired_once = True
            self.sessions.clear()

    def swipe(self, persona_id: str, like: bool) -> dict[str, bool] | None:
        if not self.deck or self.deck[0]["id"] != persona_id:
            return None
        persona = self.deck.pop(0)
        self.swipes += 1
        match = like and persona["likes_back"]
        if match:
            chat = self.chats[persona_id] = Chat(persona, script=list(persona["script"]))
            if persona["opens"]:
                self._later(self._say(chat, persona["opens"]))
        every = self.quirks.offer_every
        return {"match": match, "offer": bool(every) and self.swipes % every == 0}

    def send(self, chat_id: str, text: str, ai: bool) -> None:
        chat = self.chats[chat_id]
        chat.messages.append(self._message("me", text, ai))
        if chat.script:
            self._later(self._say(chat, chat.script.pop(0)))

    def open(self, chat_id: str) -> dict[str, Any]:
        chat = self.chats[chat_id]
        chat.unread = False
        return {
            "person": self.public(chat.persona),
            "typing": chat.typing,
            "messages": [asdict(m) for m in chat.messages],
        }

    def overview(self) -> dict[str, Any]:
        return {
            "card": self.public(self.deck[0]) if self.deck else None,
            "chats": [
                {
                    "person": self.public(chat.persona),
                    "unread": chat.unread,
                    "last": asdict(chat.messages[-1]) if chat.messages else None,
                }
                for chat in reversed(self.chats.values())
            ],
        }

    @staticmethod
    def public(persona: dict[str, Any]) -> dict[str, Any]:
        return {key: persona[key] for key in PUBLIC}

    def _message(self, author: str, text: str, ai: bool = False) -> Message:
        return Message(f"m{next(self._ids)}", author, text, ai)

    async def _say(self, chat: Chat, text: str) -> None:
        await asyncio.sleep(self.reply_delay / 2)
        chat.typing = True
        await asyncio.sleep(self.reply_delay / 2)
        chat.typing = False
        chat.messages.append(self._message("them", text))
        chat.unread = True

    def _later(self, coroutine: Any) -> None:
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
