"""Email login (D12), Bearer session resolution, personal access tokens and OAuth connections.

The login flow is split so the OAuth flow (phase 4) can reuse the pieces:
- `start(..., oauth_request_id=...)` / `start(..., connect_request_id=...)` send an email whose link points at
  `/oauth/link/<token>` / `/connect/link/<token>` (both stay in the browser that started the flow);
- `resend(login_id)` / `resend_for_request(request_id, email)` send a fresh code and link for a sign-in in progress and
  invalidate that sign-in's earlier unused emails (only the newest one works), at most once per `RESEND_COOLDOWN` per
  mailbox;
- `_claim` atomically consumes a `login_tokens` row; `_complete_login` finds or creates the user and applies the invite;
- `issue_session(kind=...)` mints any session kind; `authenticate(token, kinds=...)` resolves any Bearer token.

An app session is only ever issued to whoever holds the code or the link token (`verify_code` / `verify_link`): there
is no "approve in a browser, the app polls" path, since that let an attacker start a sign-in for someone else's email
and collect the session once the victim clicked "approve".
"""

import asyncio
import logging
import math
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from sqlalchemy import ColumnElement, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from shopping_server.auth.emails import InvalidEmail, canonical_mailbox, validate_email
from shopping_server.auth.identity import CurrentUser
from shopping_server.auth.rate_limit import RateLimiter, ip_key
from shopping_server.auth.tokens import (
    hash_code,
    hash_token,
    hashes_equal,
    new_login_code,
    new_pat,
    new_secret,
    normalize_email,
    normalize_invite_code,
)
from shopping_server.clock import utcnow
from shopping_server.config import Settings
from shopping_server.mailer import Mailer, MailerError, OutgoingEmail
from shopping_server.models import Household, LoginFailure, LoginToken, OAuthClient, OAuthRefreshToken, Session, User
from shopping_server.services.errors import Conflict, NotFound, ServiceError
from shopping_server.services.household_service import apply_invite
from shopping_server.services.sql import rowcount
from shopping_server.templating import render

logger = logging.getLogger(__name__)

LOGIN_TTL = timedelta(minutes=60)
MAX_CODE_ATTEMPTS = 5
# Wrong codes per email across all its login rows (persisted); further code checks fail until the window passes.
MAX_FAILURES_PER_DAY = 10
FAILURE_WINDOW = timedelta(hours=24)
# Sign-in emails (starts and resends) per mailbox and per client IP.
STARTS_PER_EMAIL_PER_HOUR = 8
STARTS_PER_IP_PER_HOUR = 20
# "Send again" waits this long after the last email to the same mailbox.
RESEND_COOLDOWN = timedelta(seconds=30)
# Personal access tokens: created per user per rolling day (revoked ones count), and live at once.
PAT_CREATES_PER_DAY = 10
MAX_ACTIVE_PATS = 25
LAST_USED_RESOLUTION = timedelta(minutes=1)
# App sessions expire after this long without use (sliding: every authenticated request extends it).
APP_SESSION_IDLE = timedelta(days=90)

# Session kinds accepted on `/api/*` and on `/mcp` (app session tokens are not valid on /mcp).
API_SESSION_KINDS: tuple[str, ...] = ("app", "pat")
MCP_SESSION_KINDS: tuple[str, ...] = ("pat", "oauth")

INVALID_LOGIN = "Invalid or expired code"


class RateLimited(ServiceError):
    """429 with `retry_after` seconds (sent as a `retry_after` field and a `Retry-After` header)."""

    status_code = 429

    def __init__(self, detail: str, retry_after: int | None = None) -> None:
        super().__init__(detail)
        self.retry_after = retry_after


class EmailNotSent(ServiceError):
    """The SMTP server refused or could not be reached; nothing was sent and no limit was used up."""

    status_code = 503


class LoginGone(ServiceError):
    """`auth/resend` for a sign-in that is unknown or already finished."""

    status_code = 410


class TooManyTokens(Conflict):
    pass


class InvalidLogin(ServiceError):
    status_code = 400


class TooManyFailures(InvalidLogin):
    status_code = 429


class InvalidEmailAddress(ServiceError):
    status_code = 422


TOO_MANY_FAILURES = "Too many wrong codes. Use the link in the email, or try again tomorrow."
EMAIL_NOT_SENT = "Couldn't send the email. Try again in a moment."
LOGIN_GONE = "This sign-in has ended. Enter your email again to get a new code."
TOO_MANY_TOKENS = f"You already have {MAX_ACTIVE_PATS} access tokens. Revoke one in the app (Settings → Access Tokens)."

LoginFlow = Literal["app", "oauth", "connect"]
LINK_PATHS: dict[str, str] = {"app": "auth/link", "oauth": "oauth/link", "connect": "connect/link"}


def wait_text(seconds: int) -> str:
    """`25 seconds`, `12 minutes`, `3 hours` (rounded up)."""
    if seconds < 60:
        return f"{seconds} second{'s' if seconds != 1 else ''}"
    if seconds < 3600:
        minutes = math.ceil(seconds / 60)
        return f"{minutes} minute{'s' if minutes != 1 else ''}"
    hours = math.ceil(seconds / 3600)
    return f"{hours} hour{'s' if hours != 1 else ''}"


def validity_text(ttl: timedelta) -> str:
    minutes = int(ttl.total_seconds() // 60)
    if minutes % 60 == 0:
        hours = minutes // 60
        return f"{hours} hour{'s' if hours != 1 else ''}"
    return f"{minutes} minutes"


@dataclass(frozen=True)
class LoginResult:
    token: str
    user: User
    household: Household | None


@dataclass(frozen=True)
class LinkInfo:
    email: str


@dataclass(frozen=True)
class TokenInfo:
    session_id: str
    user_id: str
    household_id: str | None
    kind: str
    client_id: str | None
    scopes: list[str]
    expires_at: datetime | None


@dataclass(frozen=True)
class OAuthLinkInfo:
    oauth_request_id: str
    email: str


@dataclass(frozen=True)
class OAuthLogin:
    oauth_request_id: str
    user_id: str
    email: str


@dataclass(frozen=True)
class Connection:
    session: Session
    client_name: str


class AuthService:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        settings: Settings,
        mailer: Mailer,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._mailer = mailer
        self._clock = clock
        self._email_limit = RateLimiter(STARTS_PER_EMAIL_PER_HOUR, timedelta(hours=1), clock)
        self._ip_limit = RateLimiter(STARTS_PER_IP_PER_HOUR, timedelta(hours=1), clock)
        # Global caps on outgoing sign-in emails (protects the SMTP account's reputation and quota).
        self._sent_hour = RateLimiter(settings.emails_per_hour, timedelta(hours=1), clock)
        self._sent_day = RateLimiter(settings.emails_per_day, timedelta(days=1), clock)
        self._resend = RateLimiter(1, RESEND_COOLDOWN, clock)
        # Serializes code checks so concurrent guesses cannot all read `attempts < 5` before any increment.
        self._code_lock = asyncio.Lock()
        # Serializes personal access token creation so the per-user limits can't be raced past.
        self._pat_lock = asyncio.Lock()

    # ------------------------------------------------------------------ login: start

    async def start(
        self,
        email: str,
        *,
        ip: str | None,
        invite_code: str | None = None,
        oauth_request_id: str | None = None,
        connect_request_id: str | None = None,
    ) -> str:
        """Starts a sign-in: creates a login token and emails its link + code. Returns the sign-in's secret `login_id`,
        which `resend` takes (app sign-ins; browser flows resend by their request id).

        Behaves identically for known and unknown emails. Raises `InvalidEmailAddress` (422) unless `email` is a single
        plain address, `RateLimited` (429, with `retry_after`) when over the per-mailbox (`+tag` ignored), per-IP (IPv6
        by /64) or global email limits, and `EmailNotSent` (503) when the email can't be handed to the SMTP server.
        Earlier sign-ins for the same email stay valid: only `resend` replaces a sign-in's code.
        """
        try:
            email = validate_email(email)
        except InvalidEmail as exc:
            raise InvalidEmailAddress(str(exc)) from exc
        login_id = new_secret()
        flow: LoginFlow = "oauth" if oauth_request_id else "connect" if connect_request_id else "app"
        await self._send_login(
            email,
            ip=ip,
            flow=flow,
            request_id=oauth_request_id or connect_request_id,
            login_id_hash=hash_token(login_id) if flow == "app" else None,
            invite_code=normalize_invite_code(invite_code or "") or None,
        )
        return login_id

    async def resend(self, login_id: str, *, ip: str | None) -> None:
        """Send again, for an app sign-in: a fresh code and link to the same email, with the same invite; the
        sign-in's earlier unused emails stop working. Raises `LoginGone` (410) if the sign-in is unknown or finished,
        `RateLimited` (429) during the `RESEND_COOLDOWN` or over the email limits, `EmailNotSent` (503)."""
        login_id_hash = hash_token(login_id)
        async with self._session_factory() as s:
            rows = (
                await s.scalars(
                    select(LoginToken)
                    .where(LoginToken.login_id_hash == login_id_hash, LoginToken.oauth_request_id.is_(None))
                    .order_by(LoginToken.created_at.desc())
                )
            ).all()
        if not rows or any(row.used_at is not None for row in rows):
            raise LoginGone(LOGIN_GONE)
        latest = rows[0]
        await self._send_login(
            latest.email,
            ip=ip,
            flow="app",
            request_id=None,
            login_id_hash=login_id_hash,
            invite_code=latest.invite_code,
            replaces=LoginToken.login_id_hash == login_id_hash,
        )

    async def resend_for_request(
        self, request_id: str, email: str, *, ip: str | None, flow: Literal["oauth", "connect"]
    ) -> None:
        """Send again, for a browser flow (OAuth or `/connect`) that already sent an email to `email`. Same limits and
        replacement rules as `resend`."""
        await self._send_login(
            email,
            ip=ip,
            flow=flow,
            request_id=request_id,
            login_id_hash=None,
            invite_code=None,
            replaces=LoginToken.oauth_request_id == request_id,
        )

    def resend_wait(self, email: str) -> int:
        """Seconds until "Send again" is allowed for `email` (0 when it is)."""
        return self._resend.retry_after(canonical_mailbox(email))

    async def _send_login(
        self,
        email: str,
        *,
        ip: str | None,
        flow: LoginFlow,
        request_id: str | None,
        login_id_hash: str | None,
        invite_code: str | None,
        replaces: ColumnElement[bool] | None = None,
    ) -> None:
        """Checks the limits, stores a new login token and emails it. When `replaces` is given (a resend), it first
        enforces the cooldown and, once the email is out, expires the other unused tokens matching it. A failed send
        removes the token and gives back the limit hits, so the user can retry at once with the old email still valid.
        """
        mailbox = canonical_mailbox(email)
        ip = ip_key(ip)
        if replaces is not None:
            wait = self._resend.retry_after(mailbox)
            if wait:
                raise RateLimited(f"Wait {wait_text(wait)} before sending another email.", wait)
        self._check_email_limits(mailbox, ip)
        hits: list[tuple[RateLimiter, str]] = [
            (self._email_limit, mailbox),
            (self._sent_hour, "all"),
            (self._sent_day, "all"),
            (self._resend, mailbox),
        ]
        if ip is not None:
            hits.append((self._ip_limit, ip))
        for limiter, key in hits:
            limiter.hit(key)

        now = self._clock()
        row_id = str(uuid.uuid4())
        code = new_login_code()
        link_token = new_secret()
        async with self._session_factory() as s, s.begin():
            s.add(
                LoginToken(
                    id=row_id,
                    email=email,
                    code_hash=hash_code(row_id, code),
                    link_token_hash=hash_token(link_token),
                    login_id_hash=login_id_hash,
                    invite_code=invite_code,
                    oauth_request_id=request_id,
                    expires_at=now + LOGIN_TTL,
                    created_at=now,
                )
            )
        link = self.link_url(link_token, flow=flow)
        try:
            await self._mailer.send(self._login_email(email, code, link, requested_at=now, flow=flow))
        except MailerError:
            logger.warning("Sign-in email (%s) could not be sent; nothing was sent", flow)
            async with self._session_factory() as s, s.begin():
                await s.execute(delete(LoginToken).where(LoginToken.id == row_id))
            for limiter, key in hits:
                limiter.release(key)
            raise EmailNotSent(EMAIL_NOT_SENT) from None
        if replaces is not None:
            async with self._session_factory() as s, s.begin():
                await s.execute(
                    update(LoginToken)
                    .where(
                        replaces,
                        LoginToken.id != row_id,
                        LoginToken.used_at.is_(None),
                        LoginToken.expires_at > now,
                    )
                    .values(expires_at=now)
                )

    def _check_email_limits(self, mailbox: str, ip: str | None) -> None:
        """Raises `RateLimited` (with the longest wait among the refusing limits) when another email isn't allowed.
        The same for every address, so it says nothing about whether an account exists."""
        refused: list[tuple[str, int]] = []
        wait = self._email_limit.retry_after(mailbox)
        if wait:
            refused.append(("Too many sign-in emails for this address. Try again in {wait}.", wait))
        wait = self._ip_limit.retry_after(ip) if ip is not None else 0
        if wait:
            refused.append(("Too many sign-in attempts from this network. Try again in {wait}.", wait))
        wait = max(self._sent_hour.retry_after("all"), self._sent_day.retry_after("all"))
        if wait:
            refused.append(("Sign-in emails are paused for a while. Try again in {wait}.", wait))
        if refused:
            longest = max(seconds for _, seconds in refused)
            raise RateLimited(refused[0][0].format(wait=wait_text(longest)), longest)

    def link_url(self, link_token: str, *, flow: LoginFlow = "app") -> str:
        # OAuth and /connect links use paths outside the AASA so they always stay in the browser.
        path = LINK_PATHS[flow]
        return f"{self._settings.public_base_url.rstrip('/')}/{path}/{link_token}"

    def _login_email(
        self, email: str, code: str, link_url: str, *, requested_at: datetime, flow: LoginFlow = "app"
    ) -> OutgoingEmail:
        context = {
            "email": email,
            "code": code,
            "link_url": link_url,
            "validity": validity_text(LOGIN_TTL),
            "flow": flow,
            "requested_at": requested_at.strftime("%-d %b %Y, %H:%M UTC"),
        }
        return OutgoingEmail(
            to=email,
            subject=f"Your Shopping List sign-in code: {code}",
            text=render("email_login.txt", **context),
            html=render("email_login.html", **context),
        )

    # ------------------------------------------------------------------ login: finish (app)

    async def verify_code(self, email: str, code: str) -> LoginResult:
        row_id = await self._match_code(normalize_email(email), code.strip(), oauth_request_id=None)
        return await self._finish(row_id)

    async def verify_link(self, link_token: str) -> LoginResult:
        async with self._session_factory() as s:
            row_id = await s.scalar(
                select(LoginToken.id).where(
                    LoginToken.link_token_hash == hash_token(link_token),
                    LoginToken.oauth_request_id.is_(None),
                )
            )
        if row_id is None:
            raise InvalidLogin(INVALID_LOGIN)
        return await self._finish(row_id)

    async def _match_code(self, email: str, code: str, *, oauth_request_id: str | None) -> str:
        """Returns the id of the live login token whose code matches; otherwise counts a failed attempt.

        Every live token for the email is checked (separate sign-ins each stay valid; a resend expires the older tokens
        of its own sign-in) and a wrong code counts against all of them, so the attempt budget does not multiply with
        sign-ins. A wrong code with a live token is also recorded in `login_failures`; after `MAX_FAILURES_PER_DAY` of
        them no code is accepted for the email until the oldest falls out of the 24 h window (`TooManyFailures`; the
        emailed link still works).
        """
        now = self._clock()
        oauth_filter = (
            LoginToken.oauth_request_id.is_(None)
            if oauth_request_id is None
            else LoginToken.oauth_request_id == oauth_request_id
        )
        async with self._code_lock, self._session_factory() as s, s.begin():
            failures = await s.scalar(
                select(func.count())
                .select_from(LoginFailure)
                .where(LoginFailure.email == email, LoginFailure.created_at > now - FAILURE_WINDOW)
            )
            if (failures or 0) >= MAX_FAILURES_PER_DAY:
                raise TooManyFailures(TOO_MANY_FAILURES)
            rows = (
                await s.scalars(
                    select(LoginToken).where(
                        LoginToken.email == email,
                        LoginToken.used_at.is_(None),
                        LoginToken.expires_at > now,
                        LoginToken.attempts < MAX_CODE_ATTEMPTS,
                        oauth_filter,
                    )
                )
            ).all()
            match: str | None = None
            for row in rows:
                # Compare every row (no early exit) in constant time.
                if hashes_equal(row.code_hash, hash_code(row.id, code)) and match is None:
                    match = row.id
            if match is None and rows:
                await s.execute(
                    update(LoginToken)
                    .where(LoginToken.id.in_([r.id for r in rows]))
                    .values(attempts=LoginToken.attempts + 1)
                )
                s.add(LoginFailure(email=email, created_at=now))
        # The attempt increment is committed above before the error is raised.
        if match is None:
            raise InvalidLogin(INVALID_LOGIN)
        return match

    async def _finish(self, row_id: str) -> LoginResult:
        async with self._session_factory() as s, s.begin():
            row = await self._claim(s, row_id)
            user, household = await self._complete_login(s, row)
            token = await self.issue_session(s, user.id, kind="app", name="Shopping List app")
            return LoginResult(token=token, user=user, household=household)

    async def _claim(self, s: AsyncSession, row_id: str) -> LoginToken:
        """Atomically marks the login token used; exactly one of code / link can win."""
        now = self._clock()
        result = await s.execute(
            update(LoginToken)
            .where(LoginToken.id == row_id, LoginToken.used_at.is_(None), LoginToken.expires_at > now)
            .values(used_at=now)
        )
        if rowcount(result) != 1:
            raise InvalidLogin(INVALID_LOGIN)
        row = await s.get(LoginToken, row_id)
        assert row is not None
        return row

    async def _complete_login(self, s: AsyncSession, row: LoginToken) -> tuple[User, Household | None]:
        now = self._clock()
        user = await s.scalar(select(User).where(User.email == row.email))
        if user is None:
            user = User(id=str(uuid.uuid4()), email=row.email, name=row.email.split("@")[0], created_at=now)
            s.add(user)
            await s.flush()
        if row.invite_code:
            await apply_invite(s, user, row.invite_code, now)
            await s.flush()
        household = await s.get(Household, user.household_id) if user.household_id else None
        return user, household

    async def issue_session(
        self,
        s: AsyncSession,
        user_id: str,
        *,
        kind: str,
        name: str = "",
        client_id: str | None = None,
        scopes: str = "",
        expires_at: datetime | None = None,
    ) -> str:
        token = new_pat() if kind == "pat" else new_secret()
        s.add(
            Session(
                id=str(uuid.uuid4()),
                user_id=user_id,
                token_hash=hash_token(token),
                kind=kind,
                name=name,
                client_id=client_id,
                scopes=scopes,
                created_at=self._clock(),
                expires_at=expires_at,
            )
        )
        await s.flush()
        return token

    # ------------------------------------------------------------------ login: finish (OAuth authorize, step 4.1)
    # These identify the user for a pending OAuth request; they never issue a session themselves.

    async def verify_oauth_code(self, oauth_request_id: str, email: str, code: str) -> OAuthLogin:
        row_id = await self._match_code(normalize_email(email), code.strip(), oauth_request_id=oauth_request_id)
        return await self._finish_oauth(row_id)

    async def oauth_link_info(self, link_token: str) -> OAuthLinkInfo | None:
        """Read-only lookup of a live OAuth sign-in link (GET pages never change state)."""
        async with self._session_factory() as s:
            row = await s.scalar(
                select(LoginToken).where(
                    LoginToken.link_token_hash == hash_token(link_token),
                    LoginToken.oauth_request_id.is_not(None),
                    LoginToken.used_at.is_(None),
                    LoginToken.expires_at > self._clock(),
                )
            )
        if row is None or row.oauth_request_id is None:
            return None
        return OAuthLinkInfo(oauth_request_id=row.oauth_request_id, email=row.email)

    async def verify_oauth_link(self, link_token: str) -> OAuthLogin:
        async with self._session_factory() as s:
            row_id = await s.scalar(
                select(LoginToken.id).where(
                    LoginToken.link_token_hash == hash_token(link_token),
                    LoginToken.oauth_request_id.is_not(None),
                )
            )
        if row_id is None:
            raise InvalidLogin(INVALID_LOGIN)
        return await self._finish_oauth(row_id)

    async def _finish_oauth(self, row_id: str) -> OAuthLogin:
        async with self._session_factory() as s, s.begin():
            row = await self._claim(s, row_id)
            assert row.oauth_request_id is not None
            user, _household = await self._complete_login(s, row)
            return OAuthLogin(oauth_request_id=row.oauth_request_id, user_id=user.id, email=user.email)

    # ------------------------------------------------------------------ login: browser link page

    async def link_info(self, link_token: str) -> LinkInfo | None:
        """Read-only (the browser page never changes state). None if unknown, used, expired or an OAuth login."""
        async with self._session_factory() as s:
            row = await s.scalar(
                select(LoginToken).where(
                    LoginToken.link_token_hash == hash_token(link_token),
                    LoginToken.oauth_request_id.is_(None),
                    LoginToken.used_at.is_(None),
                    LoginToken.expires_at > self._clock(),
                )
            )
        return LinkInfo(email=row.email) if row else None

    # ------------------------------------------------------------------ Bearer sessions

    async def authenticate(self, token: str, kinds: Sequence[str] = API_SESSION_KINDS) -> CurrentUser | None:
        info = await self.resolve_token(token, kinds)
        if info is None:
            return None
        return CurrentUser(
            user_id=info.user_id, household_id=info.household_id, session_id=info.session_id, kind=info.kind
        )

    async def resolve_token(self, token: str, kinds: Sequence[str]) -> TokenInfo | None:
        """Looks up a live (not revoked, not expired) session of one of `kinds`; touches `last_used_at`.

        App sessions also expire after `APP_SESSION_IDLE` without use (sliding, from `last_used_at`).
        """
        now = self._clock()
        async with self._session_factory() as s:
            row = (
                await s.execute(
                    select(
                        Session.id,
                        Session.user_id,
                        Session.kind,
                        Session.client_id,
                        Session.scopes,
                        Session.expires_at,
                        Session.last_used_at,
                        User.household_id,
                    )
                    .join(User, User.id == Session.user_id)
                    .where(
                        Session.token_hash == hash_token(token),
                        Session.kind.in_(kinds),
                        Session.revoked_at.is_(None),
                        or_(Session.expires_at.is_(None), Session.expires_at > now),
                        or_(
                            Session.kind != "app",
                            func.coalesce(Session.last_used_at, Session.created_at) > now - APP_SESSION_IDLE,
                        ),
                    )
                )
            ).first()
            if row is None:
                return None
            cutoff = now - LAST_USED_RESOLUTION
            if row.last_used_at is None or row.last_used_at <= cutoff:
                await s.execute(
                    update(Session)
                    .where(
                        Session.id == row.id,
                        or_(Session.last_used_at.is_(None), Session.last_used_at <= cutoff),
                    )
                    .values(last_used_at=now)
                )
                await s.commit()
        return TokenInfo(
            session_id=row.id,
            user_id=row.user_id,
            household_id=row.household_id,
            kind=row.kind,
            client_id=row.client_id,
            scopes=row.scopes.split(),
            expires_at=row.expires_at,
        )

    async def revoke_session(self, session_id: str) -> None:
        async with self._session_factory() as s, s.begin():
            await s.execute(
                update(Session)
                .where(Session.id == session_id, Session.revoked_at.is_(None))
                .values(revoked_at=self._clock())
            )

    # ------------------------------------------------------------------ app sessions (devices)

    async def list_app_sessions(self, user_id: str) -> list[Session]:
        """The user's live app sessions (not revoked, used within `APP_SESSION_IDLE`)."""
        cutoff = self._clock() - APP_SESSION_IDLE
        async with self._session_factory() as s:
            rows = await s.scalars(
                select(Session)
                .where(
                    Session.user_id == user_id,
                    Session.kind == "app",
                    Session.revoked_at.is_(None),
                    func.coalesce(Session.last_used_at, Session.created_at) > cutoff,
                )
                .order_by(Session.created_at)
            )
            return list(rows.all())

    async def revoke_app_session(self, user_id: str, session_id: str) -> None:
        async with self._session_factory() as s, s.begin():
            await self._revoke_owned(s, user_id, session_id, "app")

    async def revoke_other_app_sessions(self, user_id: str, keep_session_id: str) -> int:
        """Signs out every other app session of the user ("sign out everywhere else"); returns how many."""
        async with self._session_factory() as s, s.begin():
            result = await s.execute(
                update(Session)
                .where(
                    Session.user_id == user_id,
                    Session.kind == "app",
                    Session.id != keep_session_id,
                    Session.revoked_at.is_(None),
                )
                .values(revoked_at=self._clock())
            )
            return rowcount(result)

    # ------------------------------------------------------------------ maintenance

    async def purge_expired(self) -> None:
        """Deletes stale login rows and failure records, and drops idle rate-limiter keys (periodic task)."""
        now = self._clock()
        async with self._session_factory() as s, s.begin():
            await s.execute(delete(LoginToken).where(LoginToken.expires_at < now - timedelta(days=1)))
            await s.execute(delete(LoginFailure).where(LoginFailure.created_at < now - FAILURE_WINDOW))
        for limiter in (self._email_limit, self._ip_limit, self._sent_hour, self._sent_day, self._resend):
            limiter.purge()

    # ------------------------------------------------------------------ personal access tokens

    async def create_pat(
        self, user_id: str, name: str, *, claim: Callable[[AsyncSession], Awaitable[bool]] | None = None
    ) -> tuple[Session, str]:
        """Creates a personal access token. Refuses (`TooManyTokens`, 409) when the user has `MAX_ACTIVE_PATS` live
        tokens and (`RateLimited`, 429) after `PAT_CREATES_PER_DAY` creations in the last 24 h.

        `claim` runs in the same transaction after the limit checks; when it returns False nothing is created and
        `NotFound` is raised (`/connect` uses it to consume its pending request exactly once).
        """
        now = self._clock()
        async with self._pat_lock, self._session_factory() as s, s.begin():
            active = await s.scalar(
                select(func.count())
                .select_from(Session)
                .where(Session.user_id == user_id, Session.kind == "pat", Session.revoked_at.is_(None))
            )
            if (active or 0) >= MAX_ACTIVE_PATS:
                raise TooManyTokens(TOO_MANY_TOKENS)
            recent = (
                await s.scalars(
                    select(Session.created_at)
                    .where(
                        Session.user_id == user_id,
                        Session.kind == "pat",
                        Session.created_at > now - timedelta(days=1),
                    )
                    .order_by(Session.created_at)
                )
            ).all()
            if len(recent) >= PAT_CREATES_PER_DAY:
                blocking = recent[len(recent) - PAT_CREATES_PER_DAY]
                wait = max(1, math.ceil((blocking + timedelta(days=1) - now).total_seconds()))
                raise RateLimited(
                    f"You've created {PAT_CREATES_PER_DAY} access tokens today. Try again in {wait_text(wait)}.", wait
                )
            if claim is not None and not await claim(s):
                raise NotFound("Expired or already used")
            token = await self.issue_session(s, user_id, kind="pat", name=name)
            session = await s.scalar(select(Session).where(Session.token_hash == hash_token(token)))
            assert session is not None
            return session, token

    async def list_pats(self, user_id: str) -> list[Session]:
        return await self._list_sessions(user_id, "pat")

    async def revoke_pat(self, user_id: str, session_id: str) -> None:
        async with self._session_factory() as s, s.begin():
            await self._revoke_owned(s, user_id, session_id, "pat")

    # ------------------------------------------------------------------ OAuth connections

    async def list_connections(self, user_id: str) -> list[Connection]:
        async with self._session_factory() as s:
            rows = (
                await s.execute(
                    select(Session, OAuthClient.client_name)
                    .outerjoin(OAuthClient, OAuthClient.client_id == Session.client_id)
                    .where(Session.user_id == user_id, Session.kind == "oauth", Session.revoked_at.is_(None))
                    .order_by(Session.created_at)
                )
            ).all()
            return [Connection(session=row[0], client_name=row[1] or row[0].name or "") for row in rows]

    async def revoke_connection(self, user_id: str, session_id: str) -> None:
        async with self._session_factory() as s, s.begin():
            await self._revoke_owned(s, user_id, session_id, "oauth")
            await s.execute(
                update(OAuthRefreshToken)
                .where(OAuthRefreshToken.session_id == session_id, OAuthRefreshToken.revoked_at.is_(None))
                .values(revoked_at=self._clock())
            )

    async def _list_sessions(self, user_id: str, kind: str) -> list[Session]:
        async with self._session_factory() as s:
            rows = await s.scalars(
                select(Session)
                .where(Session.user_id == user_id, Session.kind == kind, Session.revoked_at.is_(None))
                .order_by(Session.created_at)
            )
            return list(rows.all())

    async def _revoke_owned(self, s: AsyncSession, user_id: str, session_id: str, kind: str) -> None:
        result = await s.execute(
            update(Session)
            .where(
                Session.id == session_id,
                Session.user_id == user_id,
                Session.kind == kind,
                Session.revoked_at.is_(None),
            )
            .values(revoked_at=self._clock())
        )
        if rowcount(result) == 0:
            raise NotFound("Not found")
