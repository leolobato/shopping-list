"""Pure ASGI middleware (SSE and `/mcp` stream, so no `BaseHTTPMiddleware`).

Reverse proxies often can't apply per-path body or rate limits, so the app enforces them itself:
- `BodyLimitMiddleware`: request body caps by path, counting streamed/chunked bodies too (413);
- `PathRateLimitMiddleware`: per-client-IP rates on `/register` and `/authorize` (429), IPv6 keyed by /64;
- `SecurityHeadersMiddleware`: nosniff, no framing, no referrer on every response; a CSP on HTML. HSTS comes from the
  proxy.
"""

from collections.abc import Callable
from datetime import datetime, timedelta

from starlette.datastructures import MutableHeaders
from starlette.middleware.body_limit import RequestBodyLimitMiddleware
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from shopping_server.auth.rate_limit import RateLimiter, ip_key

KB = 1024
MB = 1024 * KB
DEFAULT_BODY_LIMIT = 64 * KB
# (path prefix, limit): first match wins; exact paths are listed as their own prefix with an exact flag.
BODY_LIMITS: list[tuple[str, bool, int]] = [
    ("/register", True, 16 * KB),
    ("/token", True, 16 * KB),
    ("/revoke", True, 16 * KB),
    ("/api/recipes/", False, 16 * MB),
    # A batch is up to 200 ops of up to ~2.6 KB each (500-char text + 2000-char note): an offline queue flush.
    ("/api/ops", True, 1 * MB),
    # MCP tool calls carry item batches and recipe text.
    ("/mcp", True, 1 * MB),
]

HTML_CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; frame-ancestors 'none'; base-uri 'none'"


def body_limit_for(path: str) -> int:
    for prefix, exact, limit in BODY_LIMITS:
        if (path == prefix or path == prefix.rstrip("/")) if exact else path.startswith(prefix):
            return limit
    return DEFAULT_BODY_LIMIT


class BodyLimitMiddleware:
    """Starlette's `RequestBodyLimitMiddleware` with the limit chosen by path (`body_limit_for`)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self._limited: dict[int, RequestBodyLimitMiddleware] = {}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = body_limit_for(scope.get("path", ""))
        limited = self._limited.get(limit)
        if limited is None:
            limited = self._limited[limit] = RequestBodyLimitMiddleware(self.app, max_body_size=limit)
        await limited(scope, receive, send)


class PathRateLimitMiddleware:
    """Per-client-IP limits on unauthenticated endpoints that create rows (`/register`, `/authorize`)."""

    def __init__(self, app: ASGIApp, limits: dict[str, RateLimiter]) -> None:
        self.app = app
        self.limits = limits

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        limiter = self.limits.get(scope.get("path", "")) if scope["type"] == "http" else None
        if limiter is not None and scope.get("method") != "OPTIONS":
            client = scope.get("client")
            key = ip_key(client[0] if client else None) or "unknown"
            if not limiter.try_hit(key):
                response = JSONResponse(
                    {"error": "too_many_requests", "error_description": "Too many requests. Try again later."},
                    status_code=429,
                    headers={"Retry-After": "3600"},
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


def oauth_rate_limits(
    clock: Callable[[], datetime], *, registrations_per_hour: int, authorize_per_hour: int
) -> dict[str, RateLimiter]:
    hour = timedelta(hours=1)
    return {
        "/register": RateLimiter(registrations_per_hour, hour, clock),
        "/authorize": RateLimiter(authorize_per_hour, hour, clock),
    }


class SecurityHeadersMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.setdefault("X-Content-Type-Options", "nosniff")
                headers.setdefault("X-Frame-Options", "DENY")
                headers.setdefault("Referrer-Policy", "no-referrer")
                if headers.get("content-type", "").startswith("text/html"):
                    headers.setdefault("Content-Security-Policy", HTML_CSP)
            await send(message)

        await self.app(scope, receive, send_with_headers)
