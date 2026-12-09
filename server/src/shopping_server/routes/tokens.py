from fastapi import APIRouter, Depends, Response, status

from shopping_server.auth.deps import CurrentUser, current_user
from shopping_server.routes.auth import get_auth_service
from shopping_server.schemas.account import ConnectionOut, TokenCreate, TokenCreated, TokenOut
from shopping_server.services.auth_service import AuthService

router = APIRouter(prefix="/api")


@router.get("/tokens", response_model=list[TokenOut])
async def list_tokens(
    user: CurrentUser = Depends(current_user),
    service: AuthService = Depends(get_auth_service),
) -> list[TokenOut]:
    return [TokenOut.model_validate(s) for s in await service.list_pats(user.user_id)]


@router.post("/tokens", status_code=status.HTTP_201_CREATED, response_model=TokenCreated)
async def create_token(
    body: TokenCreate,
    user: CurrentUser = Depends(current_user),
    service: AuthService = Depends(get_auth_service),
) -> TokenCreated:
    session, token = await service.create_pat(user.user_id, body.name)
    return TokenCreated(
        id=session.id, name=session.name, created_at=session.created_at, last_used_at=session.last_used_at, token=token
    )


@router.delete("/tokens/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_token(
    token_id: str,
    user: CurrentUser = Depends(current_user),
    service: AuthService = Depends(get_auth_service),
) -> Response:
    await service.revoke_pat(user.user_id, token_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/connections", response_model=list[ConnectionOut])
async def list_connections(
    user: CurrentUser = Depends(current_user),
    service: AuthService = Depends(get_auth_service),
) -> list[ConnectionOut]:
    return [
        ConnectionOut(
            id=c.session.id,
            client_id=c.session.client_id,
            client_name=c.client_name,
            created_at=c.session.created_at,
            last_used_at=c.session.last_used_at,
        )
        for c in await service.list_connections(user.user_id)
    ]


@router.delete("/connections/{connection_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_connection(
    connection_id: str,
    user: CurrentUser = Depends(current_user),
    service: AuthService = Depends(get_auth_service),
) -> Response:
    await service.revoke_connection(user.user_id, connection_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
