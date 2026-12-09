"""`/connect`: a personal access token for an agent that can't do OAuth (headless machines, no localhost redirect).

Flow: `GET /connect` (email form) → `POST /connect/start` creates a pending request bound to this browser and emails a
code + `/connect/link/<token>` (`POST /connect/resend` sends a fresh one) → `POST /connect/code`, or the link's confirm
page (`GET`/`POST /connect/link/<token>`, only in the browser that started) identifies the user → `GET /connect?req=…`
asks for the agent's name → `POST /connect/token` consumes the request and creates the token, which is shown once in
that response (never in a URL, a cookie or a log; reloading says the page expired).

Same protections as the OAuth pages: the request never moves to another browser (cookie `connect_browser`, path
`/connect`), every form carries a CSRF token derived from that cookie, the email limits and wrong-code caps of
`AuthService` apply, and pages are `no-store` / `no-referrer` / not framable. The token is an ordinary personal access
token (`kind=pat`): list, ops, events, recipes and `/mcp` only, listed and revocable in the app, and subject to the
per-user token limits in `AuthService.create_pat`.
"""

from typing import Any

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, Response

from shopping_server.auth.browser import Browser, error_page, page, redirect
from shopping_server.auth.deps import client_ip
from shopping_server.auth.emails import InvalidEmail, validate_email
from shopping_server.auth.tokens import new_secret
from shopping_server.oauth.pages import RESENT, other_browser_page
from shopping_server.routes.auth import get_auth_service, get_household_service
from shopping_server.services.auth_service import (
    AuthService,
    EmailNotSent,
    InvalidLogin,
    RateLimited,
    TooManyTokens,
)
from shopping_server.services.connect_service import CONNECT_REQUEST_TTL, ConnectService, PendingConnect
from shopping_server.services.errors import NotFound
from shopping_server.services.household_service import HouseholdService

router = APIRouter(prefix="/connect")

COOKIE = "connect_browser"
MAX_AGENT_NAME = 60
START_PURPOSE = "connect:start"

EXPIRED = "This page has expired or was already used. Start again to get a new token."
OTHER_BROWSER = "This sign-in was started in a different browser. Continue there, or start again here."
LINK_EXPIRED = "This sign-in link has expired or was already used. Start again to get a new one."
NO_HOUSEHOLD = (
    "Your account isn't part of a household yet, so there's no list to connect. Open the Shopping List app to create "
    "one or join with an invite, then come back here."
)
NAME_REQUIRED = f"Enter a name for the agent (up to {MAX_AGENT_NAME} characters)."


def get_connect_service(request: Request) -> ConnectService:
    service: ConnectService = request.app.state.connect_service
    return service


def _browser(request: Request) -> Browser:
    return Browser(request, cookie=COOKIE, path="/connect", ttl=CONNECT_REQUEST_TTL)


def _expired(request: Request, browser: Browser, message: str = EXPIRED, status_code: int = 404) -> Response:
    return error_page(
        request, browser, "Start again", message, status_code, link_url="/connect", link_text="Start again"
    )


def _login_context(browser: Browser, auth: AuthService, pending: PendingConnect | None, **extra: Any) -> dict[str, Any]:
    email = pending.email if pending else None
    return {
        "flow": "connect",
        "heading": "Connect an agent",
        "req": pending.id if pending else "",
        "csrf": browser.csrf(f"connect:{pending.id}" if pending else START_PURPOSE),
        "email": email,
        "resend_wait": auth.resend_wait(email) if email else 0,
        "urls": {
            "email": "/connect/start",
            "code": "/connect/code",
            "resend": "/connect/resend",
            "change": "/connect",
        },
        **extra,
    }


async def _owned(request: Request, browser: Browser, connect: ConnectService, req: str) -> PendingConnect | Response:
    pending = await connect.get(req)
    if pending is None:
        return _expired(request, browser)
    if not browser.owns(pending.browser_hash):
        return _expired(request, browser, OTHER_BROWSER, 403)
    return pending


async def _posted(
    request: Request, browser: Browser, connect: ConnectService, req: str, csrf: str
) -> PendingConnect | Response:
    result = await _owned(request, browser, connect, req)
    if isinstance(result, PendingConnect) and not browser.csrf_ok(f"connect:{req}", csrf):
        return error_page(request, browser, "Session expired", "Please reload the page and try again.", 403)
    return result


async def _name_step(
    request: Request,
    browser: Browser,
    pending: PendingConnect,
    households: HouseholdService,
    *,
    error: str | None = None,
    name: str = "",
    status_code: int = 200,
) -> Response:
    assert pending.user_id is not None
    user, household = await households.get_user(pending.user_id)
    if household is None:
        return error_page(request, browser, "Join a household first", NO_HOUSEHOLD, 403)
    return page(
        request,
        browser,
        "connect_name.html",
        status_code,
        req=pending.id,
        csrf=browser.csrf(f"connect:{pending.id}"),
        email=user.email,
        household_name=household.name,
        max_name=MAX_AGENT_NAME,
        name=name,
        error=error,
    )


# ---------------------------------------------------------------------------- email → code


@router.get("", response_class=HTMLResponse)
async def connect_page(
    request: Request,
    req: str = "",
    resent: bool = False,
    connect: ConnectService = Depends(get_connect_service),
    auth: AuthService = Depends(get_auth_service),
    households: HouseholdService = Depends(get_household_service),
) -> Response:
    browser = _browser(request)
    if not req:
        return page(request, browser, "oauth_login.html", **_login_context(browser, auth, None, step="email"))
    pending = await _owned(request, browser, connect, req)
    if not isinstance(pending, PendingConnect):
        return pending
    if pending.user_id is None:
        notice = RESENT if resent else None
        context = _login_context(browser, auth, pending, step="code", notice=notice)
        return page(request, browser, "oauth_login.html", **context)
    return await _name_step(request, browser, pending, households)


@router.post("/start", response_class=HTMLResponse)
async def connect_start(
    request: Request,
    csrf: str = Form(""),
    email: str = Form(""),
    connect: ConnectService = Depends(get_connect_service),
    auth: AuthService = Depends(get_auth_service),
) -> Response:
    browser = _browser(request)
    if not browser.csrf_ok(START_PURPOSE, csrf):
        return error_page(request, browser, "Session expired", "Please reload the page and try again.", 403)
    try:
        email = validate_email(email)
    except InvalidEmail as exc:
        context = _login_context(browser, auth, None, step="email", email=email, error=str(exc))
        return page(request, browser, "oauth_login.html", 400, **context)
    request_id = new_secret()
    try:
        await auth.start(email, ip=client_ip(request), connect_request_id=request_id)
    except (RateLimited, EmailNotSent) as exc:
        context = _login_context(browser, auth, None, step="email", email=email, error=exc.detail)
        return page(request, browser, "oauth_login.html", exc.status_code, **context)
    await connect.create(request_id, browser_hash=browser.hash, email=email)
    return redirect(browser, f"/connect?req={request_id}")


@router.post("/resend", response_class=HTMLResponse)
async def connect_resend(
    request: Request,
    req: str = Form(""),
    csrf: str = Form(""),
    connect: ConnectService = Depends(get_connect_service),
    auth: AuthService = Depends(get_auth_service),
) -> Response:
    browser = _browser(request)
    pending = await _posted(request, browser, connect, req, csrf)
    if not isinstance(pending, PendingConnect):
        return pending
    if pending.user_id is not None:
        return redirect(browser, f"/connect?req={pending.id}")
    try:
        await auth.resend_for_request(pending.id, pending.email, ip=client_ip(request), flow="connect")
    except (RateLimited, EmailNotSent) as exc:
        context = _login_context(browser, auth, pending, step="code", error=exc.detail)
        return page(request, browser, "oauth_login.html", exc.status_code, **context)
    return redirect(browser, f"/connect?req={pending.id}&resent=1")


@router.post("/code", response_class=HTMLResponse)
async def connect_code(
    request: Request,
    req: str = Form(""),
    csrf: str = Form(""),
    code: str = Form(""),
    connect: ConnectService = Depends(get_connect_service),
    auth: AuthService = Depends(get_auth_service),
) -> Response:
    browser = _browser(request)
    pending = await _posted(request, browser, connect, req, csrf)
    if not isinstance(pending, PendingConnect):
        return pending
    if pending.user_id is None:
        try:
            login = await auth.verify_oauth_code(pending.id, pending.email, code)
        except InvalidLogin as exc:
            context = _login_context(browser, auth, pending, step="code", error=exc.detail)
            return page(request, browser, "oauth_login.html", exc.status_code, **context)
        await connect.set_user(pending.id, login.user_id)
    return redirect(browser, f"/connect?req={pending.id}")


# ---------------------------------------------------------------------------- emailed link (stays in the browser)


async def _link_request(
    request: Request, browser: Browser, token: str, connect: ConnectService, auth: AuthService
) -> PendingConnect | Response:
    info = await auth.oauth_link_info(token)
    pending = await connect.get(info.oauth_request_id) if info else None
    if info is None or pending is None:
        return _expired(request, browser, LINK_EXPIRED)
    # Checked before the link is used, so opening it in the wrong browser doesn't burn it.
    if not browser.owns(pending.browser_hash):
        return other_browser_page(request, browser)
    return pending


@router.get("/link/{token}", response_class=HTMLResponse)
async def connect_link_page(
    request: Request,
    token: str,
    connect: ConnectService = Depends(get_connect_service),
    auth: AuthService = Depends(get_auth_service),
) -> Response:
    browser = _browser(request)
    pending = await _link_request(request, browser, token, connect, auth)
    if not isinstance(pending, PendingConnect):
        return pending
    return page(
        request,
        browser,
        "connect_link.html",
        email=pending.email,
        action=request.url.path,
        csrf=browser.csrf(f"connect-link:{token}"),
    )


@router.post("/link/{token}", response_class=HTMLResponse)
async def connect_link_continue(
    request: Request,
    token: str,
    csrf: str = Form(""),
    connect: ConnectService = Depends(get_connect_service),
    auth: AuthService = Depends(get_auth_service),
) -> Response:
    browser = _browser(request)
    if not browser.csrf_ok(f"connect-link:{token}", csrf):
        return error_page(request, browser, "Session expired", "Open the link from your email again.", 403)
    pending = await _link_request(request, browser, token, connect, auth)
    if not isinstance(pending, PendingConnect):
        return pending
    try:
        login = await auth.verify_oauth_link(token)
    except InvalidLogin:
        return _expired(request, browser, LINK_EXPIRED)
    await connect.set_user(pending.id, login.user_id)
    return redirect(browser, f"/connect?req={pending.id}")


# ---------------------------------------------------------------------------- agent name → token (shown once)


@router.post("/token", response_class=HTMLResponse)
async def connect_token(
    request: Request,
    req: str = Form(""),
    csrf: str = Form(""),
    name: str = Form(""),
    connect: ConnectService = Depends(get_connect_service),
    auth: AuthService = Depends(get_auth_service),
    households: HouseholdService = Depends(get_household_service),
) -> Response:
    browser = _browser(request)
    pending = await _posted(request, browser, connect, req, csrf)
    if not isinstance(pending, PendingConnect):
        return pending
    if pending.user_id is None:
        return redirect(browser, f"/connect?req={pending.id}")
    user_id = pending.user_id
    agent_name = " ".join(name.split())
    if not agent_name or len(agent_name) > MAX_AGENT_NAME:
        return await _name_step(
            request, browser, pending, households, error=NAME_REQUIRED, name=agent_name, status_code=400
        )
    user, household = await households.get_user(user_id)
    if household is None:
        return error_page(request, browser, "Join a household first", NO_HOUSEHOLD, 403)

    async def claim(s: Any) -> bool:
        return await connect.claim(s, pending.id, user_id)

    try:
        _session, token = await auth.create_pat(user_id, agent_name, claim=claim)
    except (RateLimited, TooManyTokens) as exc:
        return await _name_step(
            request, browser, pending, households, error=exc.detail, name=agent_name, status_code=exc.status_code
        )
    except NotFound:
        return _expired(request, browser)
    mcp_url = request.app.state.settings.mcp_url
    return page(
        request,
        browser,
        "connect_token.html",
        script=True,
        token=token,
        agent_name=agent_name,
        email=user.email,
        household_name=household.name,
        mcp_url=mcp_url,
    )
