"""Pending `/connect` flows: a browser signs in by email, then mints a personal access token for an agent.

A request is bound to the browser that started it (`browser_hash`, the hash of its `/connect` cookie) and to the email
typed there; its login tokens carry its id in `login_tokens.oauth_request_id`, so their codes and links only work for
this request (never for the app or an OAuth request). It is answered once: `claim` marks it completed in the same
transaction that creates the token.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from shopping_server.clock import utcnow
from shopping_server.models import ConnectRequest, LoginToken
from shopping_server.services.sql import rowcount

CONNECT_REQUEST_TTL = timedelta(minutes=60)


@dataclass(frozen=True)
class PendingConnect:
    id: str
    browser_hash: str
    email: str
    user_id: str | None


class ConnectService:
    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession], clock: Callable[[], datetime] = utcnow
    ) -> None:
        self._session_factory = session_factory
        self._clock = clock

    async def create(self, request_id: str, *, browser_hash: str, email: str) -> None:
        now = self._clock()
        async with self._session_factory() as s, s.begin():
            s.add(
                ConnectRequest(
                    id=request_id,
                    browser_hash=browser_hash,
                    email=email,
                    expires_at=now + CONNECT_REQUEST_TTL,
                    created_at=now,
                )
            )

    async def get(self, request_id: str) -> PendingConnect | None:
        """A live (unexpired, not yet answered) request."""
        if not request_id:
            return None
        async with self._session_factory() as s:
            row = await s.scalar(
                select(ConnectRequest).where(
                    ConnectRequest.id == request_id,
                    ConnectRequest.completed_at.is_(None),
                    ConnectRequest.expires_at > self._clock(),
                )
            )
        if row is None:
            return None
        return PendingConnect(id=row.id, browser_hash=row.browser_hash, email=row.email, user_id=row.user_id)

    async def set_user(self, request_id: str, user_id: str) -> None:
        async with self._session_factory() as s, s.begin():
            await s.execute(
                update(ConnectRequest)
                .where(ConnectRequest.id == request_id, ConnectRequest.completed_at.is_(None))
                .values(user_id=user_id)
            )

    async def claim(self, s: AsyncSession, request_id: str, user_id: str) -> bool:
        """Marks the request completed (inside the caller's transaction); False if it was answered or expired, or was
        not signed in as `user_id`."""
        now = self._clock()
        result = await s.execute(
            update(ConnectRequest)
            .where(
                ConnectRequest.id == request_id,
                ConnectRequest.user_id == user_id,
                ConnectRequest.completed_at.is_(None),
                ConnectRequest.expires_at > now,
            )
            .values(completed_at=now)
        )
        return rowcount(result) == 1

    async def purge_expired(self) -> None:
        """Deletes answered or expired requests and their login tokens (periodic task)."""
        now = self._clock()
        done = select(ConnectRequest.id).where(
            (ConnectRequest.expires_at < now) | ConnectRequest.completed_at.is_not(None)
        )
        async with self._session_factory() as s, s.begin():
            await s.execute(delete(LoginToken).where(LoginToken.oauth_request_id.in_(done)))
            await s.execute(
                delete(ConnectRequest).where(
                    (ConnectRequest.expires_at < now) | ConnectRequest.completed_at.is_not(None)
                )
            )
