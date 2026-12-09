"""Auth dependencies: Bearer token → `CurrentUser`.

Default-deny for personal access tokens: `current_user` / `require_household` accept app sessions only (account,
household, invite, member, token, connection and session management). The list, ops, events and recipe routes opt in
to PATs with `current_user_or_pat` / `require_household_or_pat` (PATs also work on `/mcp`, resolved by the OAuth
provider). Tests may override `current_user` via `app.dependency_overrides[current_user]`; the PAT-accepting
dependencies build on it, so one override covers both.
"""

from fastapi import Depends, HTTPException, Request, status

from shopping_server.auth.identity import CurrentUser, HouseholdUser
from shopping_server.services.auth_service import API_SESSION_KINDS, AuthService

__all__ = [
    "CurrentUser",
    "HouseholdUser",
    "bearer_token",
    "client_ip",
    "current_user",
    "current_user_or_pat",
    "require_household",
    "require_household_or_pat",
]

PAT_NOT_ALLOWED = "Personal access tokens can't be used for this. Use the Shopping List app."


def bearer_token(request: Request) -> str | None:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    token = token.strip()
    return token if scheme.lower() == "bearer" and token else None


def client_ip(request: Request) -> str | None:
    """Client address for rate limiting. Behind a reverse proxy this relies on uvicorn's proxy headers
    handling (`FORWARDED_ALLOW_IPS` must list the proxy), otherwise every request shares the proxy's IP."""
    return request.client.host if request.client else None


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(status.HTTP_401_UNAUTHORIZED, detail, headers={"WWW-Authenticate": "Bearer"})


async def _authenticate(request: Request) -> CurrentUser:
    """Any API token (app session or PAT); cached on the request so both dependencies resolve it once."""
    cached = getattr(request.state, "api_user", None)
    if isinstance(cached, CurrentUser):
        return cached
    token = bearer_token(request)
    if token is None:
        raise _unauthorized("Missing bearer token")
    service: AuthService = request.app.state.auth_service
    user = await service.authenticate(token, kinds=API_SESSION_KINDS)
    if user is None:
        raise _unauthorized("Invalid or expired token")
    request.state.api_user = user
    return user


async def current_user(request: Request) -> CurrentUser:
    """App sessions only (403 for personal access tokens)."""
    user = await _authenticate(request)
    if user.kind == "pat":
        raise HTTPException(status.HTTP_403_FORBIDDEN, PAT_NOT_ALLOWED)
    return user


async def current_user_or_pat(request: Request) -> CurrentUser:
    """App sessions and personal access tokens (list, ops, events, recipes). Honours a `current_user` override."""
    override = request.app.dependency_overrides.get(current_user)
    if override is not None:
        result = override()
        assert isinstance(result, CurrentUser)
        return result
    return await _authenticate(request)


def _household(user: CurrentUser) -> HouseholdUser:
    if user.household_id is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "User does not belong to a household")
    return HouseholdUser(user_id=user.user_id, household_id=user.household_id)


async def require_household(user: CurrentUser = Depends(current_user)) -> HouseholdUser:
    return _household(user)


async def require_household_or_pat(user: CurrentUser = Depends(current_user_or_pat)) -> HouseholdUser:
    return _household(user)
