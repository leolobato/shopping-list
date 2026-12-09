"""Browser state for the server-rendered sign-in flows (`/oauth/*` and `/connect`).

Each flow identifies the browser driving it by one random cookie (HttpOnly, SameSite=Lax, Secure on https, scoped to
the flow's path). A pending request stores the hash of that cookie and only that browser can continue it; every form
carries a CSRF token derived from the cookie and the form's purpose. No browser session is ever created.
"""

import secrets
from datetime import timedelta
from typing import Any

from fastapi import Request
from fastapi.responses import RedirectResponse, Response

from shopping_server.auth.tokens import hash_token, hashes_equal, new_secret
from shopping_server.middleware import HTML_CSP
from shopping_server.templating import templates

PAGE_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY"}


class Browser:
    """The flow's random cookie; a new one is issued (and set on the response) if missing."""

    def __init__(self, request: Request, *, cookie: str, path: str, ttl: timedelta) -> None:
        existing = request.cookies.get(cookie)
        self.is_new = not existing
        self.secret = existing or new_secret()
        self.https = request.app.state.settings.public_base_url.startswith("https://")
        self._cookie = cookie
        self._path = path
        self._ttl = ttl

    @property
    def hash(self) -> str:
        return hash_token(self.secret)

    def csrf(self, purpose: str) -> str:
        return hash_token(f"csrf:{self.secret}:{purpose}")

    def csrf_ok(self, purpose: str, token: str) -> bool:
        return not self.is_new and hashes_equal(self.csrf(purpose), token)

    def owns(self, browser_hash: str | None) -> bool:
        return not self.is_new and browser_hash is not None and hashes_equal(browser_hash, self.hash)

    def attach(self, response: Response) -> Response:
        # Re-set on every response so the cookie outlives the pending request it drives.
        response.set_cookie(
            self._cookie,
            self.secret,
            max_age=int(self._ttl.total_seconds()),
            path=self._path,
            httponly=True,
            samesite="lax",
            secure=self.https,
        )
        return response


def page(
    request: Request,
    browser: Browser,
    template: str,
    status_code: int = 200,
    /,
    *,
    script: bool = False,
    **context: Any,
) -> Response:
    """Renders `template` with the no-store / no-referrer / no-framing headers. With `script`, the page's inline
    `<script nonce="{{ nonce }}">` is allowed by a per-response CSP (every other page runs no script at all)."""
    headers = dict(PAGE_HEADERS)
    if script:
        nonce = secrets.token_urlsafe(16)
        context["nonce"] = nonce
        headers["Content-Security-Policy"] = f"{HTML_CSP}; script-src 'nonce-{nonce}'"
    response = templates.TemplateResponse(request, template, context, status_code=status_code, headers=headers)
    return browser.attach(response)


def error_page(
    request: Request, browser: Browser, title: str, message: str, status_code: int = 400, /, **context: Any
) -> Response:
    return page(request, browser, "error.html", status_code, title=title, message=message, **context)


def redirect(browser: Browser, url: str) -> Response:
    return browser.attach(RedirectResponse(url, status_code=303, headers=PAGE_HEADERS))
