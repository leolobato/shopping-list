from fastapi import APIRouter, Depends, Request, Response, status

from shopping_server.auth.deps import CurrentUser, HouseholdUser, current_user, require_household
from shopping_server.models import Invite
from shopping_server.routes.auth import get_household_service
from shopping_server.schemas.account import (
    HouseholdCreate,
    HouseholdOut,
    HouseholdPatch,
    HouseholdSettings,
    HouseholdSummary,
    InviteOut,
    JoinRequest,
    UserOut,
)
from shopping_server.services.household_service import HouseholdService, HouseholdView

router = APIRouter(prefix="/api")


def _household_out(view: HouseholdView, request: Request) -> HouseholdOut:
    return HouseholdOut(
        id=view.household.id,
        name=view.household.name,
        members=[UserOut.model_validate(m) for m in view.members],
        settings=HouseholdSettings(staples=view.staples, llm_cleanup=view.household.llm_cleanup),
        llm_available=bool(request.app.state.settings.anthropic_api_key),
    )


def _invite_out(invite: Invite, service: HouseholdService) -> InviteOut:
    return InviteOut(code=invite.code, url=service.invite_url(invite.code), expires_at=invite.expires_at)


@router.post("/households", status_code=status.HTTP_201_CREATED, response_model=HouseholdSummary)
async def create_household(
    body: HouseholdCreate,
    user: CurrentUser = Depends(current_user),
    service: HouseholdService = Depends(get_household_service),
) -> HouseholdSummary:
    return HouseholdSummary.model_validate(await service.create_household(user.user_id, body.name))


@router.post("/households/join", response_model=HouseholdSummary)
async def join_household(
    body: JoinRequest,
    user: CurrentUser = Depends(current_user),
    service: HouseholdService = Depends(get_household_service),
) -> HouseholdSummary:
    return HouseholdSummary.model_validate(await service.join(user.user_id, body.invite_code))


@router.get("/household", response_model=HouseholdOut)
async def get_household(
    request: Request,
    user: HouseholdUser = Depends(require_household),
    service: HouseholdService = Depends(get_household_service),
) -> HouseholdOut:
    return _household_out(await service.get_household(user.household_id), request)


@router.patch("/household", response_model=HouseholdOut)
async def patch_household(
    body: HouseholdPatch,
    request: Request,
    user: HouseholdUser = Depends(require_household),
    service: HouseholdService = Depends(get_household_service),
) -> HouseholdOut:
    view = await service.update_household(
        user.household_id, name=body.name, staples=body.staples, llm_cleanup=body.llm_cleanup
    )
    return _household_out(view, request)


@router.get("/household/invites", response_model=list[InviteOut])
async def list_invites(
    user: HouseholdUser = Depends(require_household),
    service: HouseholdService = Depends(get_household_service),
) -> list[InviteOut]:
    return [_invite_out(i, service) for i in await service.list_invites(user.household_id)]


@router.post("/household/invites", status_code=status.HTTP_201_CREATED, response_model=InviteOut)
async def create_invite(
    user: HouseholdUser = Depends(require_household),
    service: HouseholdService = Depends(get_household_service),
) -> InviteOut:
    return _invite_out(await service.create_invite(user.household_id, user.user_id), service)


@router.delete("/household/invites/{code}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_invite(
    code: str,
    user: HouseholdUser = Depends(require_household),
    service: HouseholdService = Depends(get_household_service),
) -> Response:
    await service.revoke_invite(user.household_id, code)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/household/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_member(
    user_id: str,
    user: HouseholdUser = Depends(require_household),
    service: HouseholdService = Depends(get_household_service),
) -> Response:
    await service.remove_member(user.household_id, user.user_id, user_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/household/leave", status_code=status.HTTP_204_NO_CONTENT)
async def leave_household(
    user: HouseholdUser = Depends(require_household),
    service: HouseholdService = Depends(get_household_service),
) -> Response:
    await service.leave(user.user_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
