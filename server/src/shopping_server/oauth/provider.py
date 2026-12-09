"""OAuth 2.1 authorization server for the MCP endpoint (plan step 4.1, decision D14).

Implements the `mcp` SDK's `OAuthAuthorizationServerProvider` on top of our tables:
- `oauth_clients`: dynamically registered clients (a trimmed RFC 7591 record in `client_info_json`, with the SHA-256 of
  the client secret instead of the secret; `oauth/routes.py: HashedClientAuthenticator` checks it);
- `oauth_requests`: a pending /authorize request while the browser signs in and consents (see `oauth/pages.py`);
- `oauth_codes`: single-use authorization codes (S256 PKCE is checked by the SDK's token handler);
- `sessions(kind=oauth)`: one row per grant ("connection"); its opaque 1 h access token rotates in place on refresh;
- `oauth_refresh_tokens`: rotating refresh tokens; presenting a rotated one again revokes the whole grant.

The SDK's handlers compare expiries against `time.time()`, while this service runs on an injectable clock (tests use a
fixed one), so expiry is enforced here with our clock and the SDK receives `time.time() + remaining`.
"""

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import SplitResult, urlsplit

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    IdentityAssertionParams,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import InvalidRedirectUriError, OAuthClientInformationFull, OAuthToken
from pydantic import AnyUrl
from sqlalchemy import delete, exists, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from shopping_server.auth.tokens import hash_token, new_secret
from shopping_server.clock import utcnow
from shopping_server.config import Settings
from shopping_server.models import LoginToken, OAuthClient, OAuthCode, OAuthRefreshToken, OAuthRequest, Session
from shopping_server.services.auth_service import MCP_SESSION_KINDS, AuthService
from shopping_server.services.sql import rowcount

ACCESS_TOKEN_TTL = timedelta(hours=1)
REFRESH_TOKEN_TTL = timedelta(days=60)
AUTH_CODE_TTL = timedelta(minutes=5)
REQUEST_TTL = timedelta(minutes=60)

# Dynamic client registration limits (anyone can register, so every stored byte is bounded).
MAX_REDIRECT_URIS = 10
MAX_REDIRECT_URI_LENGTH = 2000
MAX_CLIENT_NAME = 200
# A registered client that never got a grant is deleted after this long.
IDLE_CLIENT_TTL = timedelta(hours=24)
_STORED_FIELDS = ("client_id", "client_id_issued_at", "grant_types", "response_types", "token_endpoint_auth_method")

LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "[::1]", "::1"})
# `client_id` reported for personal access tokens (DCR client ids are UUIDs, so this never matches one).
PAT_CLIENT_ID = "pat"


def _is_loopback(parts: SplitResult) -> bool:
    return parts.scheme == "http" and (parts.hostname or "") in LOOPBACK_HOSTS


def redirect_uri_allowed(uri: str) -> bool:
    """Registered redirect URIs must be https, or http on a loopback host (RFC 8252 native apps)."""
    parts = urlsplit(uri)
    if parts.fragment or not parts.hostname:
        return False
    return parts.scheme == "https" or _is_loopback(parts)


def _same_loopback_target(requested: str, registered: str) -> bool:
    """RFC 8252 §7.3: loopback redirect URIs match regardless of port."""
    a, b = urlsplit(requested), urlsplit(registered)
    return (
        _is_loopback(a)
        and _is_loopback(b)
        and a.hostname == b.hostname
        and (a.path or "/") == (b.path or "/")
        and a.query == b.query
    )


def stored_client_record(client_info: OAuthClientInformationFull) -> dict[str, Any]:
    """What is kept of a registration: no free-form metadata, and the secret only as a SHA-256 hash."""
    full = client_info.model_dump(mode="json", exclude_none=True)
    record: dict[str, Any] = {k: full[k] for k in _STORED_FIELDS if k in full}
    record["client_name"] = (client_info.client_name or "").strip()[:MAX_CLIENT_NAME]
    record["redirect_uris"] = [str(u) for u in client_info.redirect_uris or []]
    if client_info.client_secret:
        record["client_secret_hash"] = hash_token(client_info.client_secret)
    return record


class ShoppingClient(OAuthClientInformationFull):
    """Client record with our redirect and scope rules (the SDK calls these from its /authorize handler).

    `client_secret` is always None here: only `client_secret_hash` is stored, and `HashedClientAuthenticator` (not the
    SDK's plaintext comparison) authenticates confidential clients at /token and /revoke.
    """

    client_secret_hash: str | None = None

    def validate_redirect_uri(self, redirect_uri: AnyUrl | None) -> AnyUrl:
        registered = [str(u) for u in self.redirect_uris or []]
        if redirect_uri is None:
            if len(registered) == 1:
                return AnyUrl(registered[0])
            raise InvalidRedirectUriError("redirect_uri must be specified unless the client has exactly one")
        requested = str(redirect_uri)
        if requested in registered or any(_same_loopback_target(requested, r) for r in registered):
            return redirect_uri
        raise InvalidRedirectUriError(f"Redirect URI '{requested}' not registered for client")

    def validate_scope(self, requested_scope: str | None) -> list[str] | None:
        # Scopes are not used for authorization (a grant can do everything its user can on the list), so any
        # requested scope is accepted and echoed rather than failing clients that send their own defaults.
        return requested_scope.split() if requested_scope else None


@dataclass(frozen=True)
class PendingRequest:
    id: str
    client_id: str
    client_name: str
    state: str | None
    scopes: list[str]
    code_challenge: str
    redirect_uri: str
    redirect_uri_provided_explicitly: bool
    resource: str | None
    browser_hash: str | None
    email: str | None
    user_id: str | None


class ShoppingOAuthProvider:
    """`OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]` backed by the database.

    Created with the app; `bind()` attaches the database and auth service once the lifespan has opened them.
    """

    def __init__(self, settings: Settings, clock: Callable[[], datetime] = utcnow) -> None:
        self._settings = settings
        self._clock = clock
        self._session_factory: async_sessionmaker[AsyncSession] | None = None
        self._auth: AuthService | None = None

    def bind(self, session_factory: async_sessionmaker[AsyncSession], auth_service: AuthService) -> None:
        self._session_factory = session_factory
        self._auth = auth_service

    @property
    def db(self) -> async_sessionmaker[AsyncSession]:
        assert self._session_factory is not None, "provider used before the app lifespan started"
        return self._session_factory

    @property
    def auth(self) -> AuthService:
        assert self._auth is not None, "provider used before the app lifespan started"
        return self._auth

    @property
    def issuer(self) -> str:
        return self._settings.base_url

    @property
    def resource_url(self) -> str:
        return self._settings.mcp_url

    def _epoch(self, when: datetime) -> int:
        """Converts an expiry on our clock to wall-clock epoch seconds for the SDK's `time.time()` checks."""
        return int(time.time() + (when - self._clock()).total_seconds())

    def resource_allowed(self, resource: str | None) -> bool:
        """RFC 8707: the only protected resource here is the MCP endpoint (the bare origin is accepted too)."""
        if resource is None:
            return True
        parts = urlsplit(resource.strip())
        normalized = f"{parts.scheme.lower()}://{parts.netloc.lower()}{parts.path.rstrip('/')}"
        base = urlsplit(self._settings.base_url)
        origin = f"{base.scheme.lower()}://{base.netloc.lower()}"
        return not parts.query and not parts.fragment and normalized in (origin, origin + "/mcp")

    # ------------------------------------------------------------------ clients (RFC 7591)

    async def get_client(self, client_id: str) -> ShoppingClient | None:
        async with self.db() as s:
            row = await s.get(OAuthClient, client_id)
        if row is None:
            return None
        if row.client_info_json:
            record = json.loads(row.client_info_json)
            if isinstance(record.get("client_secret"), str):  # a record written before secrets were hashed
                record["client_secret_hash"] = hash_token(record["client_secret"])
            record.pop("client_secret", None)
            record.pop("client_secret_expires_at", None)
            known = set(ShoppingClient.model_fields)
            return ShoppingClient.model_validate({k: v for k, v in record.items() if k in known})
        return ShoppingClient(
            client_id=row.client_id,
            client_name=row.client_name or None,
            redirect_uris=[AnyUrl(u) for u in json.loads(row.redirect_uris_json)],
            token_endpoint_auth_method="none",
        )

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        """Stores a trimmed record (`stored_client_record`). Refuses more than `MAX_REDIRECT_URIS` redirect URIs (each
        at most `MAX_REDIRECT_URI_LENGTH`), non-https/loopback ones, and any registration once `MAX_OAUTH_CLIENTS`
        clients exist (idle ones are purged after a day by `purge_expired`)."""
        uris = [str(u) for u in client_info.redirect_uris or []]
        if len(uris) > MAX_REDIRECT_URIS or any(len(u) > MAX_REDIRECT_URI_LENGTH for u in uris):
            raise RegistrationError(
                "invalid_redirect_uri",
                f"At most {MAX_REDIRECT_URIS} redirect URIs of up to {MAX_REDIRECT_URI_LENGTH} characters",
            )
        bad = [u for u in uris if not redirect_uri_allowed(u)]
        if not uris or bad:
            raise RegistrationError(
                "invalid_redirect_uri",
                f"Redirect URIs must use https or http on localhost/127.0.0.1: {', '.join(bad)[:500] or 'none given'}",
            )
        record = stored_client_record(client_info)
        async with self.db() as s, s.begin():
            count = await s.scalar(select(func.count()).select_from(OAuthClient))
            if (count or 0) >= self._settings.max_oauth_clients:
                raise RegistrationError(
                    "invalid_client_metadata", "Registration is temporarily unavailable. Try again later."
                )
            s.add(
                OAuthClient(
                    client_id=client_info.client_id,
                    client_name=record["client_name"],
                    redirect_uris_json=json.dumps(uris),
                    client_info_json=json.dumps(record),
                    created_at=self._clock(),
                )
            )

    async def purge_expired(self) -> None:
        """Periodic cleanup: answered/expired pending requests, stale codes, expired refresh tokens, and registered
        clients older than `IDLE_CLIENT_TTL` that never got a live grant (no unrevoked session, no live refresh token,
        no live pending request)."""
        now = self._clock()
        async with self.db() as s, s.begin():
            done_requests = select(OAuthRequest.id).where(
                (OAuthRequest.expires_at < now) | OAuthRequest.completed_at.is_not(None)
            )
            # Login rows of finished OAuth requests are useless (their request is gone).
            await s.execute(delete(LoginToken).where(LoginToken.oauth_request_id.in_(done_requests)))
            await s.execute(
                delete(OAuthRequest).where((OAuthRequest.expires_at < now) | OAuthRequest.completed_at.is_not(None))
            )
            await s.execute(delete(OAuthCode).where(OAuthCode.expires_at < now - timedelta(hours=1)))
            await s.execute(delete(OAuthRefreshToken).where(OAuthRefreshToken.expires_at < now))
            live_session = exists().where(
                Session.client_id == OAuthClient.client_id, Session.kind == "oauth", Session.revoked_at.is_(None)
            )
            live_request = exists().where(OAuthRequest.client_id == OAuthClient.client_id)
            await s.execute(
                delete(OAuthClient).where(OAuthClient.created_at < now - IDLE_CLIENT_TTL, ~live_session, ~live_request)
            )

    # ------------------------------------------------------------------ /authorize → our login pages

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        if not self.resource_allowed(params.resource):
            raise AuthorizeError("invalid_target", f"Unknown resource; use {self.resource_url}")
        now = self._clock()
        request_id = new_secret()
        async with self.db() as s, s.begin():
            # Abandoned requests and stale codes are removed by `purge_expired` (periodic); /authorize is rate-limited
            # per IP by `middleware.PathRateLimitMiddleware`.
            s.add(
                OAuthRequest(
                    id=request_id,
                    client_id=client.client_id,
                    params_json=json.dumps(
                        {
                            "state": params.state,
                            "scopes": params.scopes or [],
                            "code_challenge": params.code_challenge,
                            "redirect_uri": str(params.redirect_uri),
                            "redirect_uri_provided_explicitly": params.redirect_uri_provided_explicitly,
                            "resource": params.resource,
                        }
                    ),
                    expires_at=now + REQUEST_TTL,
                    created_at=now,
                )
            )
        return f"{self._settings.base_url}/oauth/login?req={request_id}"

    async def get_request(self, request_id: str) -> PendingRequest | None:
        """A live (unexpired, not yet answered) pending request."""
        async with self.db() as s:
            row = (
                await s.execute(
                    select(OAuthRequest, OAuthClient.client_name)
                    .join(OAuthClient, OAuthClient.client_id == OAuthRequest.client_id)
                    .where(
                        OAuthRequest.id == request_id,
                        OAuthRequest.completed_at.is_(None),
                        OAuthRequest.expires_at > self._clock(),
                    )
                )
            ).first()
        if row is None:
            return None
        req, client_name = row
        params = json.loads(req.params_json)
        return PendingRequest(
            id=req.id,
            client_id=req.client_id,
            client_name=client_name or "",
            state=params["state"],
            scopes=params["scopes"],
            code_challenge=params["code_challenge"],
            redirect_uri=params["redirect_uri"],
            redirect_uri_provided_explicitly=params["redirect_uri_provided_explicitly"],
            resource=params["resource"],
            browser_hash=req.browser_hash,
            email=req.email,
            user_id=req.user_id,
        )

    async def update_request(self, request_id: str, **values: Any) -> None:
        """Sets `browser_hash`, `email` and/or `user_id` on a live pending request."""
        allowed = {"browser_hash", "email", "user_id"}
        assert set(values) <= allowed, values
        async with self.db() as s, s.begin():
            await s.execute(
                update(OAuthRequest)
                .where(OAuthRequest.id == request_id, OAuthRequest.completed_at.is_(None))
                .values(**values)
            )

    async def complete_request(self, request: PendingRequest, *, approved: bool) -> str | None:
        """Answers the request once (Allow → new code, Deny → access_denied). Returns the client redirect URL,
        or None if the request was already answered or expired meanwhile."""
        now = self._clock()
        code = new_secret()
        async with self.db() as s, s.begin():
            result = await s.execute(
                update(OAuthRequest)
                .where(
                    OAuthRequest.id == request.id,
                    OAuthRequest.completed_at.is_(None),
                    OAuthRequest.expires_at > now,
                )
                .values(completed_at=now)
            )
            if rowcount(result) != 1:
                return None
            if approved:
                assert request.user_id is not None
                s.add(
                    OAuthCode(
                        code_hash=hash_token(code),
                        client_id=request.client_id,
                        user_id=request.user_id,
                        code_challenge=request.code_challenge,
                        redirect_uri=request.redirect_uri,
                        redirect_uri_provided_explicitly=request.redirect_uri_provided_explicitly,
                        resource=request.resource,
                        scopes=" ".join(request.scopes),
                        expires_at=now + AUTH_CODE_TTL,
                    )
                )
        if approved:
            return construct_redirect_uri(request.redirect_uri, code=code, state=request.state, iss=self.issuer)
        return construct_redirect_uri(
            request.redirect_uri,
            error="access_denied",
            error_description="The user denied access",
            state=request.state,
            iss=self.issuer,
        )

    # ------------------------------------------------------------------ /token: authorization code

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        async with self.db() as s:
            row = await s.get(OAuthCode, hash_token(authorization_code))
        if row is None or row.client_id != client.client_id or row.used_at is not None:
            return None
        if row.expires_at <= self._clock():
            return None
        return AuthorizationCode(
            code=authorization_code,
            scopes=row.scopes.split(),
            expires_at=self._epoch(row.expires_at),
            client_id=row.client_id,
            code_challenge=row.code_challenge,
            redirect_uri=AnyUrl(row.redirect_uri),
            redirect_uri_provided_explicitly=row.redirect_uri_provided_explicitly,
            resource=row.resource,
            subject=row.user_id,
        )

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        now = self._clock()
        async with self.db() as s, s.begin():
            result = await s.execute(
                update(OAuthCode)
                .where(
                    OAuthCode.code_hash == hash_token(authorization_code.code),
                    OAuthCode.client_id == client.client_id,
                    OAuthCode.used_at.is_(None),
                    OAuthCode.expires_at > now,
                )
                .values(used_at=now)
            )
            if rowcount(result) != 1 or authorization_code.subject is None:
                raise TokenError("invalid_grant", "authorization code is invalid or was already used")
            access = await self.auth.issue_session(
                s,
                authorization_code.subject,
                kind="oauth",
                name=(client.client_name or "")[:200],
                client_id=client.client_id,
                scopes=" ".join(authorization_code.scopes),
                expires_at=now + ACCESS_TOKEN_TTL,
            )
            session_id = await s.scalar(select(Session.id).where(Session.token_hash == hash_token(access)))
            assert session_id is not None
            refresh = self._add_refresh_token(s, session_id, now)
        return self._token_response(access, refresh, authorization_code.scopes)

    def _add_refresh_token(self, s: AsyncSession, session_id: str, now: datetime) -> str:
        token = new_secret()
        s.add(
            OAuthRefreshToken(token_hash=hash_token(token), session_id=session_id, expires_at=now + REFRESH_TOKEN_TTL)
        )
        return token

    def _token_response(self, access: str, refresh: str, scopes: list[str]) -> OAuthToken:
        return OAuthToken(
            access_token=access,
            token_type="Bearer",
            expires_in=int(ACCESS_TOKEN_TTL.total_seconds()),
            scope=" ".join(scopes) or None,
            refresh_token=refresh,
        )

    # ------------------------------------------------------------------ /token: refresh (rotating)

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> RefreshToken | None:
        now = self._clock()
        async with self.db() as s:
            row = (
                await s.execute(
                    select(OAuthRefreshToken, Session)
                    .join(Session, Session.id == OAuthRefreshToken.session_id)
                    .where(OAuthRefreshToken.token_hash == hash_token(refresh_token))
                )
            ).first()
        if row is None:
            return None
        rt, session = row
        if rt.revoked_at is not None:
            if rt.replaced_by is not None:
                # A rotated refresh token was presented again: it may have leaked, so end the whole grant.
                await self._revoke_grant(session.id)
            return None
        if session.revoked_at is not None or session.kind != "oauth" or session.client_id != client.client_id:
            return None
        if rt.expires_at <= now:
            return None
        return RefreshToken(
            token=refresh_token,
            client_id=client.client_id,
            scopes=session.scopes.split(),
            expires_at=self._epoch(rt.expires_at),
            resource=self.resource_url,
            subject=session.user_id,
        )

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]
    ) -> OAuthToken:
        now = self._clock()
        old_hash = hash_token(refresh_token.token)
        new_refresh = new_secret()
        new_access = new_secret()
        async with self.db() as s, s.begin():
            session_id = await s.scalar(
                select(OAuthRefreshToken.session_id).where(OAuthRefreshToken.token_hash == old_hash)
            )
            result = await s.execute(
                update(OAuthRefreshToken)
                .where(
                    OAuthRefreshToken.token_hash == old_hash,
                    OAuthRefreshToken.revoked_at.is_(None),
                    OAuthRefreshToken.expires_at > now,
                )
                .values(revoked_at=now, replaced_by=hash_token(new_refresh))
            )
            if session_id is None or rowcount(result) != 1:
                raise TokenError("invalid_grant", "refresh token is invalid or was already used")
            # The grant keeps its row (a stable connection id); only its access token rotates.
            result = await s.execute(
                update(Session)
                .where(Session.id == session_id, Session.revoked_at.is_(None))
                .values(token_hash=hash_token(new_access), expires_at=now + ACCESS_TOKEN_TTL, scopes=" ".join(scopes))
            )
            if rowcount(result) != 1:
                raise TokenError("invalid_grant", "the connection was revoked")
            s.add(
                OAuthRefreshToken(
                    token_hash=hash_token(new_refresh), session_id=session_id, expires_at=now + REFRESH_TOKEN_TTL
                )
            )
        return self._token_response(new_access, new_refresh, scopes)

    # ------------------------------------------------------------------ access tokens (also personal access tokens)

    async def load_access_token(self, token: str) -> AccessToken | None:
        """Resolves OAuth access tokens and `pat_…` personal access tokens; app session tokens are refused."""
        info = await self.auth.resolve_token(token, MCP_SESSION_KINDS)
        if info is None:
            return None
        return AccessToken(
            token=token,
            client_id=info.client_id if info.kind == "oauth" and info.client_id else PAT_CLIENT_ID,
            scopes=info.scopes,
            expires_at=self._epoch(info.expires_at) if info.expires_at else None,
            # Every token is bound to the single protected resource (validated at /authorize).
            resource=self.resource_url,
            subject=info.user_id,
            claims={
                "iss": self.issuer,
                "household_id": info.household_id,
                "session_id": info.session_id,
                "kind": info.kind,
            },
        )

    async def verify_token(self, token: str) -> AccessToken | None:
        """`TokenVerifier` protocol, used by the /mcp bearer middleware."""
        return await self.load_access_token(token)

    async def exchange_identity_assertion(
        self, client: OAuthClientInformationFull, params: IdentityAssertionParams
    ) -> OAuthToken:
        raise TokenError("unsupported_grant_type", "The JWT bearer grant is not supported")

    # ------------------------------------------------------------------ revocation (RFC 7009)

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        async with self.db() as s:
            if isinstance(token, AccessToken):
                session_id = await s.scalar(
                    select(Session.id).where(Session.token_hash == hash_token(token.token), Session.kind == "oauth")
                )
            else:
                session_id = await s.scalar(
                    select(OAuthRefreshToken.session_id).where(OAuthRefreshToken.token_hash == hash_token(token.token))
                )
        if session_id is not None:
            await self._revoke_grant(session_id)

    async def _revoke_grant(self, session_id: str) -> None:
        now = self._clock()
        async with self.db() as s, s.begin():
            await s.execute(
                update(Session)
                .where(Session.id == session_id, Session.kind == "oauth", Session.revoked_at.is_(None))
                .values(revoked_at=now)
            )
            await s.execute(
                update(OAuthRefreshToken)
                .where(OAuthRefreshToken.session_id == session_id, OAuthRefreshToken.revoked_at.is_(None))
                .values(revoked_at=now)
            )
