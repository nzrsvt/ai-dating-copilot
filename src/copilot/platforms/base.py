"""What the engine needs from a site. Supporting another site means writing one such adapter."""

from collections.abc import Sequence
from typing import Protocol

from ..domain import Message, Person


class SignedOut(Exception):
    """The site ended the session. The engine signs in again and carries on."""


class Overtaken(Exception):
    """They wrote something new before our message went out. Nothing was sent."""


class DatingPlatform(Protocol):
    async def sign_in(self) -> None: ...

    async def rest(self) -> None:
        """Paused. Let go of the browser, `sign_in` comes before anything else."""

    async def next_person(self) -> Person | None:
        """The profile on screen, or None when there is nobody left today."""

    async def swipe(self, person: Person, like: bool) -> bool:
        """Return True if it is a match."""

    async def waiting_chats(self) -> Sequence[str]:
        """Ids of chats with an unread message, and of matches nobody has written to."""

    async def read_chat(self, chat_id: str) -> Sequence[Message]: ...

    async def send(self, chat_id: str, text: str, by_ai: bool, reply_to: str | None) -> None:
        """Send, or raise Overtaken if `reply_to` is no longer their newest message."""
