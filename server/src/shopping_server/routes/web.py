"""Server-rendered pages for email links and Universal Links (D16). They never change state."""

from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse

from shopping_server.routes.auth import get_auth_service, get_household_service
from shopping_server.services.auth_service import AuthService
from shopping_server.services.household_service import HouseholdService
from shopping_server.templating import templates

router = APIRouter()

# Pages carry secrets in their URL: never cache them or leak them via Referer.
PAGE_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}

LINK_EXPIRED = "This sign-in link has expired or was already used. Request a new one from the app."


def _page(request: Request, name: str, status_code: int = 200, **context: Any) -> HTMLResponse:
    return templates.TemplateResponse(request, name, context, status_code=status_code, headers=PAGE_HEADERS)


def _error(request: Request, title: str, message: str, status_code: int = 404) -> HTMLResponse:
    return _page(request, "error.html", status_code, title=title, message=message)


@router.get("/auth/link/{token}", response_class=HTMLResponse)
async def auth_link_page(
    request: Request, token: str, service: AuthService = Depends(get_auth_service)
) -> HTMLResponse:
    """The sign-in link opened in a browser instead of the app (no Universal Link). It never approves or reveals
    anything: only the app holding the link (or someone typing the code) can sign in."""
    info = await service.link_info(token)
    if info is None:
        return _error(request, "Link expired", LINK_EXPIRED)
    return _page(request, "link_open_in_app.html")


@router.get("/invite/{code}", response_class=HTMLResponse)
async def invite_page(
    request: Request, code: str, service: HouseholdService = Depends(get_household_service)
) -> HTMLResponse:
    found = await service.invite_landing(code)
    if found is None:
        return _error(request, "Invite not valid", "This invite has expired or was revoked. Ask for a new one.")
    invite, household = found
    return _page(
        request, "invite.html", household_name=household.name, code=invite.code, url=service.invite_url(invite.code)
    )


@router.get("/.well-known/apple-app-site-association")
async def apple_app_site_association(request: Request) -> JSONResponse:
    settings = request.app.state.settings
    app_id = f"{settings.apple_team_id}.{settings.app_bundle_id}"
    return JSONResponse(
        {
            "applinks": {
                "details": [
                    {
                        "appIDs": [app_id],
                        "components": [{"/": "/auth/link/*"}, {"/": "/invite/*"}],
                    }
                ]
            }
        },
        media_type="application/json",
    )
