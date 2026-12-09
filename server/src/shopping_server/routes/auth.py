from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse

from shopping_server.auth.deps import CurrentUser, client_ip, current_user, current_user_or_pat
from shopping_server.schemas.account import (
    HouseholdSummary,
    LoginResponse,
    MeOut,
    MePatch,
    ResendRequest,
    RevokeOthersOut,
    SessionOut,
    StartRequest,
    StartResponse,
    UserOut,
    VerifyRequest,
)
from shopping_server.services.auth_service import AuthService, LoginResult
from shopping_server.services.household_service import HouseholdService

router = APIRouter(prefix="/api")


def get_auth_service(request: Request) -> AuthService:
    return request.app.state.auth_service


def get_household_service(request: Request) -> HouseholdService:
    return request.app.state.household_service


def _login_response(result: LoginResult) -> LoginResponse:
    return LoginResponse(
        token=result.token,
        user=UserOut.model_validate(result.user),
        household=HouseholdSummary.model_validate(result.household) if result.household else None,
    )


@router.post("/auth/start", status_code=status.HTTP_202_ACCEPTED, response_model=StartResponse)
async def auth_start(
    body: StartRequest,
    request: Request,
    service: AuthService = Depends(get_auth_service),
) -> StartResponse:
    """202 `{login_id}`; 429 `{detail, retry_after}` (+ `Retry-After`) over the email limits; 503 if the email can't be
    sent."""
    login_id = await service.start(body.email, ip=client_ip(request), invite_code=body.invite_code)
    return StartResponse(login_id=login_id)


@router.post("/auth/resend", status_code=status.HTTP_202_ACCEPTED, response_model=StartResponse)
async def auth_resend(
    body: ResendRequest,
    request: Request,
    service: AuthService = Depends(get_auth_service),
) -> StartResponse:
    """Send again: a fresh code and link for the sign-in `login_id`; its earlier emails stop working. 429 with
    `retry_after` within 30 s of the last email to the address (or over the email limits), 410 once the sign-in is
    finished or unknown, 503 if the email can't be sent."""
    await service.resend(body.login_id, ip=client_ip(request))
    return StartResponse(login_id=body.login_id)


@router.post("/auth/verify", response_model=LoginResponse)
async def auth_verify(body: VerifyRequest, service: AuthService = Depends(get_auth_service)) -> LoginResponse:
    if body.link_token is not None:
        result = await service.verify_link(body.link_token)
    else:
        assert body.email is not None and body.code is not None
        result = await service.verify_code(body.email, body.code)
    return _login_response(result)


POLL_GONE = "Browser approval was removed. Enter the 6-digit code from the email, or open its link on this device."


@router.post("/auth/poll", include_in_schema=False)
async def auth_poll() -> JSONResponse:
    """Removed: sessions are only issued to whoever holds the code or link (`auth/verify`). Older app builds poll
    here; 410 with `status: expired` makes them stop."""
    return JSONResponse({"status": "expired", "detail": POLL_GONE}, status_code=status.HTTP_410_GONE)


@router.post("/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
async def auth_logout(
    user: CurrentUser = Depends(current_user_or_pat),
    service: AuthService = Depends(get_auth_service),
) -> Response:
    if user.session_id is not None:
        await service.revoke_session(user.session_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/me", response_model=MeOut)
async def get_me(
    user: CurrentUser = Depends(current_user_or_pat),
    households: HouseholdService = Depends(get_household_service),
) -> MeOut:
    record, household = await households.get_user(user.user_id)
    return MeOut(
        id=record.id,
        email=record.email,
        name=record.name,
        household=HouseholdSummary.model_validate(household) if household else None,
        can_create_household=households.can_create_household(record.email),
    )


@router.patch("/me", response_model=MeOut)
async def patch_me(
    body: MePatch,
    user: CurrentUser = Depends(current_user),
    households: HouseholdService = Depends(get_household_service),
) -> MeOut:
    await households.rename_user(user.user_id, body.name)
    return await get_me(user, households)


# ---------------------------------------------------------------- app sessions (signed-in devices)


@router.get("/sessions", response_model=list[SessionOut])
async def list_sessions(
    user: CurrentUser = Depends(current_user),
    service: AuthService = Depends(get_auth_service),
) -> list[SessionOut]:
    return [
        SessionOut(
            id=s.id,
            name=s.name,
            created_at=s.created_at,
            last_used_at=s.last_used_at,
            current=s.id == user.session_id,
        )
        for s in await service.list_app_sessions(user.user_id)
    ]


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_session(
    session_id: str,
    user: CurrentUser = Depends(current_user),
    service: AuthService = Depends(get_auth_service),
) -> Response:
    await service.revoke_app_session(user.user_id, session_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/sessions/revoke-others", response_model=RevokeOthersOut)
async def revoke_other_sessions(
    user: CurrentUser = Depends(current_user),
    service: AuthService = Depends(get_auth_service),
) -> RevokeOthersOut:
    if user.session_id is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "No current session")
    return RevokeOthersOut(revoked=await service.revoke_other_app_sessions(user.user_id, user.session_id))
