"""Who may use this server. Passwords and session tokens are stored only as hashes."""

import asyncio
import hashlib
import hmac
import secrets
import time
from collections import defaultdict, deque
from collections.abc import Sequence

from sqlalchemy import ForeignKey, delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, MappedAsDataclass, mapped_column

from .billing_plans import Plan

SESSION_DAYS = 30


class Base(MappedAsDataclass, DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    email: Mapped[str] = mapped_column(unique=True)
    password: Mapped[str] = mapped_column(repr=False)
    plan: Mapped[str] = mapped_column(default=Plan.FREE)
    customer: Mapped[str | None] = mapped_column(default=None)  # Stripe ids
    subscription: Mapped[str | None] = mapped_column(default=None)


class LoginSession(Base):
    __tablename__ = "sessions"
    token: Mapped[str] = mapped_column(primary_key=True, repr=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    expires: Mapped[float]


class EmailTaken(Exception):
    pass


class TooManyAttempts(Exception):
    pass


def _hash(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=5, dklen=32)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"{salt.hex()}:{_hash(password, salt).hex()}"


def check_password(password: str, stored: str) -> bool:
    salt, expected = (bytes.fromhex(part) for part in stored.split(":"))
    return hmac.compare_digest(_hash(password, salt), expected)


# Compared against when the email is unknown, so that both cases take the same time.
_NOBODY = hash_password(secrets.token_hex())


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Accounts:
    ATTEMPTS, PER_ADDRESS, WINDOW = 5, 30, 300.0  # failed logins in so many seconds

    def __init__(self, url: str) -> None:
        self._engine = create_async_engine(url)
        self._session = async_sessionmaker(self._engine, expire_on_commit=False)
        self._attempts: defaultdict[str, deque[float]] = defaultdict(deque)

    async def open(self) -> None:
        async with self._engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    async def close(self) -> None:
        await self._engine.dispose()

    async def register(self, email: str, password: str) -> User:
        user = User(email.lower(), await asyncio.to_thread(hash_password, password))
        try:
            async with self._session.begin() as session:
                session.add(user)
        except IntegrityError as error:
            raise EmailTaken from error
        return user

    async def log_in(self, email: str, password: str, address: str) -> User | None:
        email = email.lower()
        # Per address too, or one could try one password on every account. Per pair, so that
        # nobody can lock a stranger out of their account.
        pair, limits = f"{address} {email}", {address: self.PER_ADDRESS}
        limits[pair] = self.ATTEMPTS
        if any(self._recent(key) >= limit for key, limit in limits.items()):
            raise TooManyAttempts
        for key in limits:  # counted before the slow check, so that parallel tries count as well
            self._attempts[key].append(time.monotonic())
        async with self._session() as session:
            user = await session.scalar(select(User).where(User.email == email))
        stored = user.password if user else _NOBODY
        if not await asyncio.to_thread(check_password, password, stored) or user is None:
            return None
        self._attempts.pop(pair, None)
        if self._attempts.get(address):
            self._attempts[address].pop()
        return user

    def _recent(self, key: str) -> int:
        attempts = self._attempts.get(key, deque())
        while attempts and attempts[0] < time.monotonic() - self.WINDOW:
            attempts.popleft()
        if not attempts:
            self._attempts.pop(key, None)
        return len(attempts)

    async def start_session(self, user: User) -> str:
        token = secrets.token_urlsafe(32)
        expires = time.time() + SESSION_DAYS * 86400
        async with self._session.begin() as session:
            await session.execute(delete(LoginSession).where(LoginSession.expires < time.time()))
            session.add(LoginSession(_digest(token), user.id, expires))
        return token

    async def by_token(self, token: str) -> User | None:
        query = (
            select(User)
            .join(LoginSession, LoginSession.user_id == User.id)
            .where(LoginSession.token == _digest(token), LoginSession.expires > time.time())
        )
        async with self._session() as session:
            return await session.scalar(query)

    async def end_session(self, token: str) -> None:
        async with self._session.begin() as session:
            await session.execute(delete(LoginSession).where(LoginSession.token == _digest(token)))

    async def get(self, user_id: int) -> User | None:
        async with self._session() as session:
            return await session.get(User, user_id)

    async def everyone(self) -> Sequence[User]:
        async with self._session() as session:
            return (await session.scalars(select(User))).all()

    async def set_plan(
        self, user_id: int, plan: Plan, customer: str | None, subscription: str | None
    ) -> None:
        async with self._session.begin() as session:
            await session.execute(
                update(User)
                .where(User.id == user_id)
                .values(plan=plan, customer=customer, subscription=subscription)
            )
