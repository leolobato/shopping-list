"""Browser pages behind `/authorize`: email sign-in, emailed link, consent (plan step 4.1, D12/D16).

Flow: SDK `/authorize` → `provider.authorize()` stores the pending request → `GET /oauth/login?req=…` (email form) →
`POST /oauth/login` emails a code + `/oauth/link/<token>` (`POST /oauth/login/resend` sends a fresh one and retires the
previous email) → either `POST /oauth/login/code` or the link's confirm page (`GET`/`POST /oauth/link/<token>`, never a
Universal Link) identifies the user → `GET /oauth/consent?req=…` → `POST /oauth/consent` redirects to the client with
`code`, `state` and `iss`.

Browser state is one short-lived random cookie (`auth/browser.py`: HttpOnly, SameSite=Lax, Secure on https, path
`/oauth`). The pending request is bound to the hash of that cookie, and every form carries a CSRF token derived from it.
No browser session is ever created: the verified user is attached to the pending request only. GET handlers never
change server state, except binding a fresh pending request to the browser that opens it.

A pending request never moves to another browser. Otherwise anyone could start `/authorize` with their own client,
type a victim's email, and have the victim's click on the emailed link finish the grant for the attacker. The emailed
link only works in the browser that started the request; elsewhere it says to go back there and type the code.

Every client is dynamically registered (anyone can register any `client_name`), so pages show it as an unverified app
together with the host it sends the user back to, and the name is cut to `MAX_CLIENT_LABEL` characters.
"""

from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, Response

from shopping_server.auth.browser import Browser, error_page, page, redirect
from shopping_server.auth.deps import client_ip
from shopping_server.auth.emails import InvalidEmail, validate_email
from shopping_server.oauth.provider import REQUEST_TTL, PendingRequest, ShoppingOAuthProvider
from shopping_server.routes.auth import get_auth_service, get_household_service
from shopping_server.services.auth_service import AuthService, EmailNotSent, InvalidLogin, RateLimited
from shopping_server.services.household_service import HouseholdService

router = APIRouter(prefix="/oauth")

COOKIE = "oauth_browser"

MAX_CLIENT_LABEL = 60
REQUEST_EXPIRED = "This sign-in request has expired or was already used. Go back to your app and connect again."
OTHER_BROWSER = "This sign-in was started in a different browser. Go back to your app and connect again from here."
# The emailed link opened in a browser that didn't start the request (it never continues there).
LINK_OTHER_BROWSER = (
    "This sign-in was started in a different browser. Go back to that window and type the code from this email: "
    "it's shown in the email."
)
LINK_OTHER_BROWSER_NOTE = "Didn't start this yourself? Ignore the email: nobody can continue without the code."
RESENT = "We sent a new email. Only the code and link in the newest email work."
LINK_EXPIRED = "This sign-in link has expired or was already used. Go back to your app and connect again."
NO_HOUSEHOLD = (
    "Your account isn't part of a household yet. Open the Shopping List app to create one or join with an invite, "
    "then connect again."
)


def get_provider(request: Request) -> ShoppingOAuthProvider:
    provider: ShoppingOAuthProvider = request.app.state.oauth_provider
    return provider


# ---------------------------------------------------------------------------- browser cookie + CSRF


def _browser(request: Request) -> Browser:
    return Browser(request, cookie=COOKIE, path="/oauth", ttl=REQUEST_TTL)


def _page(request: Request, browser: Browser, name: str, status_code: int = 200, **context: Any) -> Response:
    return page(request, browser, name, status_code, **context)


def _error(request: Request, browser: Browser, title: str, message: str, status_code: int = 400) -> Response:
    return error_page(request, browser, title, message, status_code)


def _redirect(browser: Browser, url: str) -> Response:
    return redirect(browser, url)


def _redirect_host(pending: PendingRequest) -> str:
    return urlsplit(pending.redirect_uri).netloc or "an unknown site"


def _client_label(pending: PendingRequest) -> str:
    """The self-declared client name, cut to `MAX_CLIENT_LABEL` (pages always show the redirect host next to it)."""
    name = " ".join(pending.client_name.split())
    if len(name) > MAX_CLIENT_LABEL:
        name = name[: MAX_CLIENT_LABEL - 1].rstrip() + "…"
    return name or urlsplit(pending.redirect_uri).hostname or "An app"


def _client_context(pending: PendingRequest) -> dict[str, Any]:
    # All clients come from dynamic registration, so none is verified.
    return {"client_name": _client_label(pending), "redirect_host": _redirect_host(pending), "unverified": True}


def _login_context(pending: PendingRequest, browser: Browser, auth: AuthService, **extra: Any) -> dict[str, Any]:
    return {
        **_client_context(pending),
        "flow": "oauth",
        "heading": "Connect an app",
        "req": pending.id,
        "csrf": browser.csrf(f"req:{pending.id}"),
        "email": pending.email,
        "resend_wait": auth.resend_wait(pending.email) if pending.email else 0,
        "urls": {
            "email": "/oauth/login",
            "code": "/oauth/login/code",
            "resend": "/oauth/login/resend",
            "change": f"/oauth/login?req={pending.id}&change=1",
        },
        **extra,
    }


async def _owned_request(
    request: Request, browser: Browser, provider: ShoppingOAuthProvider, req: str
) -> PendingRequest | Response:
    pending = await provider.get_request(req)
    if pending is None:
        return _error(request, browser, "Sign-in expired", REQUEST_EXPIRED, 404)
    if not browser.owns(pending.browser_hash):
        return _error(request, browser, "Different browser", OTHER_BROWSER, 403)
    return pending


async def _posted_request(
    request: Request, browser: Browser, provider: ShoppingOAuthProvider, req: str, csrf: str
) -> PendingRequest | Response:
    result = await _owned_request(request, browser, provider, req)
    if isinstance(result, PendingRequest) and not browser.csrf_ok(f"req:{req}", csrf):
        return _error(request, browser, "Session expired", "Please reload the page and try again.", 403)
    return result


# ---------------------------------------------------------------------------- email → code


@router.get("/login", response_class=HTMLResponse)
async def login_page(
    request: Request,
    req: str = "",
    change: bool = False,
    resent: bool = False,
    provider: ShoppingOAuthProvider = Depends(get_provider),
    auth: AuthService = Depends(get_auth_service),
) -> Response:
    browser = _browser(request)
    pending = await provider.get_request(req)
    if pending is None:
        return _error(request, browser, "Sign-in expired", REQUEST_EXPIRED, 404)
    if pending.browser_hash is None:
        # First visit right after /authorize: this browser now drives the request.
        await provider.update_request(pending.id, browser_hash=browser.hash)
    elif not browser.owns(pending.browser_hash):
        return _error(request, browser, "Different browser", OTHER_BROWSER, 403)
    if pending.user_id is not None:
        return _redirect(browser, f"/oauth/consent?req={pending.id}")
    step = "email" if change or not pending.email else "code"
    notice = RESENT if resent and step == "code" else None
    context = _login_context(pending, browser, auth, step=step, notice=notice)
    return _page(request, browser, "oauth_login.html", **context)


@router.post("/login", response_class=HTMLResponse)
async def login_submit_email(
    request: Request,
    req: str = Form(""),
    csrf: str = Form(""),
    email: str = Form(""),
    provider: ShoppingOAuthProvider = Depends(get_provider),
    auth: AuthService = Depends(get_auth_service),
) -> Response:
    browser = _browser(request)
    pending = await _posted_request(request, browser, provider, req, csrf)
    if not isinstance(pending, PendingRequest):
        return pending
    try:
        email = validate_email(email)
    except InvalidEmail as exc:
        context = _login_context(pending, browser, auth, step="email", error=str(exc))
        return _page(request, browser, "oauth_login.html", 400, **context)
    try:
        await auth.start(email, ip=client_ip(request), oauth_request_id=pending.id)
    except (RateLimited, EmailNotSent) as exc:
        context = _login_context(pending, browser, auth, step="email", error=exc.detail)
        return _page(request, browser, "oauth_login.html", exc.status_code, **context)
    await provider.update_request(pending.id, email=email)
    return _redirect(browser, f"/oauth/login?req={pending.id}")


@router.post("/login/resend", response_class=HTMLResponse)
async def login_resend(
    request: Request,
    req: str = Form(""),
    csrf: str = Form(""),
    provider: ShoppingOAuthProvider = Depends(get_provider),
    auth: AuthService = Depends(get_auth_service),
) -> Response:
    """Send again: a fresh code and link to the request's email; the earlier emails of this request stop working."""
    browser = _browser(request)
    pending = await _posted_request(request, browser, provider, req, csrf)
    if not isinstance(pending, PendingRequest):
        return pending
    if pending.email is None or pending.user_id is not None:
        return _redirect(browser, f"/oauth/login?req={pending.id}")
    try:
        await auth.resend_for_request(pending.id, pending.email, ip=client_ip(request), flow="oauth")
    except (RateLimited, EmailNotSent) as exc:
        context = _login_context(pending, browser, auth, step="code", error=exc.detail)
        return _page(request, browser, "oauth_login.html", exc.status_code, **context)
    return _redirect(browser, f"/oauth/login?req={pending.id}&resent=1")


@router.post("/login/code", response_class=HTMLResponse)
async def login_submit_code(
    request: Request,
    req: str = Form(""),
    csrf: str = Form(""),
    code: str = Form(""),
    provider: ShoppingOAuthProvider = Depends(get_provider),
    auth: AuthService = Depends(get_auth_service),
) -> Response:
    browser = _browser(request)
    pending = await _posted_request(request, browser, provider, req, csrf)
    if not isinstance(pending, PendingRequest):
        return pending
    if pending.email is None:
        return _redirect(browser, f"/oauth/login?req={pending.id}")
    try:
        login = await auth.verify_oauth_code(pending.id, pending.email, code)
    except InvalidLogin as exc:
        context = _login_context(pending, browser, auth, step="code", error=exc.detail)
        return _page(request, browser, "oauth_login.html", 400, **context)
    await provider.update_request(pending.id, user_id=login.user_id)
    return _redirect(browser, f"/oauth/consent?req={pending.id}")


# ---------------------------------------------------------------------------- emailed link (stays in the browser)


@router.get("/link/{token}", response_class=HTMLResponse)
async def link_page(
    request: Request,
    token: str,
    provider: ShoppingOAuthProvider = Depends(get_provider),
    auth: AuthService = Depends(get_auth_service),
) -> Response:
    browser = _browser(request)
    info = await auth.oauth_link_info(token)
    pending = await provider.get_request(info.oauth_request_id) if info else None
    if info is None or pending is None:
        return _error(request, browser, "Link expired", LINK_EXPIRED, 404)
    if not browser.owns(pending.browser_hash):
        return other_browser_page(request, browser)
    return _page(
        request,
        browser,
        "oauth_link.html",
        **_client_context(pending),
        email=info.email,
        action=request.url.path,
        csrf=browser.csrf(f"link:{token}"),
    )


def other_browser_page(request: Request, browser: Browser) -> Response:
    """403 for an emailed link opened in a browser that didn't start the flow: never continues, never shows the
    code, and says where to type it."""
    return error_page(
        request, browser, "Open it where you started", LINK_OTHER_BROWSER, 403, note=LINK_OTHER_BROWSER_NOTE
    )


@router.post("/link/{token}", response_class=HTMLResponse)
async def link_continue(
    request: Request,
    token: str,
    csrf: str = Form(""),
    provider: ShoppingOAuthProvider = Depends(get_provider),
    auth: AuthService = Depends(get_auth_service),
) -> Response:
    browser = _browser(request)
    if not browser.csrf_ok(f"link:{token}", csrf):
        return _error(request, browser, "Session expired", "Open the link from your email again.", 403)
    info = await auth.oauth_link_info(token)
    pending = await provider.get_request(info.oauth_request_id) if info else None
    if info is None or pending is None:
        return _error(request, browser, "Link expired", LINK_EXPIRED, 404)
    # Checked before the link is used, so opening it in the wrong browser doesn't burn it.
    if not browser.owns(pending.browser_hash):
        return other_browser_page(request, browser)
    try:
        login = await auth.verify_oauth_link(token)
    except InvalidLogin:
        return _error(request, browser, "Link expired", LINK_EXPIRED, 404)
    # The emailed link proves the email address; the request stays bound to the browser that started it.
    await provider.update_request(login.oauth_request_id, email=login.email, user_id=login.user_id)
    return _redirect(browser, f"/oauth/consent?req={login.oauth_request_id}")


# ---------------------------------------------------------------------------- consent


@router.get("/consent", response_class=HTMLResponse)
async def consent_page(
    request: Request,
    req: str = "",
    provider: ShoppingOAuthProvider = Depends(get_provider),
    households: HouseholdService = Depends(get_household_service),
) -> Response:
    browser = _browser(request)
    pending = await _owned_request(request, browser, provider, req)
    if not isinstance(pending, PendingRequest):
        return pending
    if pending.user_id is None:
        return _redirect(browser, f"/oauth/login?req={pending.id}")
    user, household = await households.get_user(pending.user_id)
    if household is None:
        return _error(request, browser, "Join a household first", NO_HOUSEHOLD, 403)
    return _page(
        request,
        browser,
        "oauth_consent.html",
        **_client_context(pending),
        household_name=household.name,
        email=user.email,
        req=pending.id,
        csrf=browser.csrf(f"req:{pending.id}"),
    )


@router.post("/consent", response_class=HTMLResponse)
async def consent_submit(
    request: Request,
    req: str = Form(""),
    csrf: str = Form(""),
    decision: str = Form(""),
    provider: ShoppingOAuthProvider = Depends(get_provider),
    households: HouseholdService = Depends(get_household_service),
) -> Response:
    browser = _browser(request)
    pending = await _posted_request(request, browser, provider, req, csrf)
    if not isinstance(pending, PendingRequest):
        return pending
    if pending.user_id is None:
        return _redirect(browser, f"/oauth/login?req={pending.id}")
    approved = decision == "allow"
    if approved:
        _user, household = await households.get_user(pending.user_id)
        if household is None:
            return _error(request, browser, "Join a household first", NO_HOUSEHOLD, 403)
    url = await provider.complete_request(pending, approved=approved)
    if url is None:
        return _error(request, browser, "Sign-in expired", REQUEST_EXPIRED, 404)
    return _redirect(browser, url)
