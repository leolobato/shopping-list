import asyncio
import logging
import os
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import datetime

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.routing import Route

from shopping_server.clock import utcnow
from shopping_server.config import Settings
from shopping_server.db import create_engine, create_session_factory
from shopping_server.events import EventsHub
from shopping_server.mailer import Mailer, create_mailer
from shopping_server.mcp_server import create_mcp_server, transport_security
from shopping_server.middleware import (
    BodyLimitMiddleware,
    PathRateLimitMiddleware,
    SecurityHeadersMiddleware,
    oauth_rate_limits,
)
from shopping_server.migrate import upgrade_to_head
from shopping_server.oauth import pages as oauth_pages
from shopping_server.oauth.provider import ShoppingOAuthProvider
from shopping_server.oauth.routes import auth_settings, oauth_routes
from shopping_server.recipes.archive import cleanup_old
from shopping_server.routes import auth as auth_routes
from shopping_server.routes import connect as connect_routes
from shopping_server.routes import household as household_routes
from shopping_server.routes import list as list_routes
from shopping_server.routes import recipes as recipe_routes
from shopping_server.routes import tokens as token_routes
from shopping_server.routes import web as web_routes
from shopping_server.services.auth_service import AuthService
from shopping_server.services.connect_service import ConnectService
from shopping_server.services.errors import ServiceError
from shopping_server.services.household_service import HouseholdService
from shopping_server.services.list_service import ListService
from shopping_server.services.recipe_service import RecipeService

logger = logging.getLogger(__name__)


class ConfigError(RuntimeError):
    """The settings are unsafe for a public deployment."""


def check_settings(settings: Settings) -> None:
    """Refuses to start a public (https) server that would log sign-in codes instead of emailing them."""
    if settings.is_https and settings.dev_email_log:
        raise ConfigError("DEV_EMAIL_LOG=true logs sign-in codes; it is refused with an https PUBLIC_BASE_URL")
    if settings.is_https and not settings.smtp_host:
        raise ConfigError("An https PUBLIC_BASE_URL needs SMTP_HOST (sign-in emails would only be logged)")


@asynccontextmanager
async def run_in_own_task(manager: AbstractAsyncContextManager[object]) -> AsyncIterator[None]:
    """Enters and exits `manager` in a dedicated task.

    The MCP session manager owns an anyio task group, which must be exited by the task that entered it; test
    fixtures may run the app lifespan's setup and teardown in different tasks.
    """
    started = asyncio.Event()
    stop = asyncio.Event()

    async def runner() -> None:
        async with manager:
            started.set()
            await stop.wait()

    task = asyncio.create_task(runner())
    waiter = asyncio.create_task(started.wait())
    await asyncio.wait({task, waiter}, return_when=asyncio.FIRST_COMPLETED)
    if task.done():
        waiter.cancel()
        task.result()  # re-raises a startup failure
    try:
        yield
    finally:
        stop.set()
        await task


def create_app(
    settings: Settings | None = None,
    *,
    mailer: Mailer | None = None,
    clock: Callable[[], datetime] = utcnow,
) -> FastAPI:
    settings = settings or Settings()
    if mailer is None:
        check_settings(settings)
        mailer = create_mailer(settings)
    oauth_provider = ShoppingOAuthProvider(settings, clock)
    rate_limits = oauth_rate_limits(
        clock,
        registrations_per_hour=settings.registrations_per_ip_per_hour,
        authorize_per_hour=settings.authorize_per_ip_per_hour,
    )

    async def run_maintenance() -> None:
        """Purges expired rows, idle OAuth clients, stale limiter keys and old import folders."""
        state = app.state
        await state.auth_service.purge_expired()
        await oauth_provider.purge_expired()
        await state.connect_service.purge_expired()
        state.recipe_service.purge()
        for limiter in rate_limits.values():
            limiter.purge()
        await asyncio.to_thread(cleanup_old, settings.data_dir)

    async def maintenance_loop() -> None:
        while True:
            await asyncio.sleep(settings.maintenance_interval_seconds)
            try:
                await run_maintenance()
            except Exception:  # noqa: BLE001 - keep the loop alive; the next run retries
                logger.exception("Periodic maintenance failed")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(upgrade_to_head, settings.db_path)
        engine = create_engine(settings.db_path)
        session_factory = create_session_factory(engine)
        app.state.engine = engine
        app.state.session_factory = session_factory
        app.state.events = EventsHub()
        app.state.list_service = ListService(
            session_factory, app.state.events, max_items=settings.max_items_per_household
        )
        app.state.auth_service = AuthService(session_factory, settings, mailer, clock)
        app.state.household_service = HouseholdService(session_factory, settings, clock)
        app.state.recipe_service = RecipeService(
            app.state.list_service, app.state.household_service, settings, clock=clock
        )
        app.state.connect_service = ConnectService(session_factory, clock)
        oauth_provider.bind(session_factory, app.state.auth_service)
        await run_maintenance()
        maintenance = asyncio.create_task(maintenance_loop())
        try:
            async with run_in_own_task(mcp.session_manager.run()):
                yield
        finally:
            maintenance.cancel()
            try:
                await maintenance
            except asyncio.CancelledError:
                pass
            await engine.dispose()

    # No interactive docs or schema on a public server.
    app = FastAPI(title="Shopping List", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.mailer = mailer
    app.state.oauth_provider = oauth_provider
    app.state.rate_limits = rate_limits
    app.state.run_maintenance = run_maintenance
    # Last added runs first: security headers on everything (413/429 included), then rates, then body limits.
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(PathRateLimitMiddleware, limits=rate_limits)
    app.add_middleware(SecurityHeadersMiddleware)

    @app.exception_handler(ServiceError)
    async def service_error(_request: Request, exc: ServiceError) -> JSONResponse:
        retry_after = getattr(exc, "retry_after", None)
        if retry_after is None:
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        return JSONResponse(
            {"detail": exc.detail, "retry_after": retry_after},
            status_code=exc.status_code,
            headers={"Retry-After": str(retry_after)},
        )

    @app.get("/healthz")
    async def healthz() -> dict[str, bool]:
        return {"ok": True}

    app.include_router(list_routes.router)
    app.include_router(recipe_routes.router)
    app.include_router(auth_routes.router)
    app.include_router(household_routes.router)
    app.include_router(token_routes.router)
    app.include_router(web_routes.router)
    app.include_router(oauth_pages.router)
    app.include_router(connect_routes.router)

    # MCP + OAuth (step 4): SDK auth endpoints and well-known metadata at the origin root, Streamable HTTP at /mcp.
    oauth = auth_settings(oauth_provider)
    app.router.routes.extend(oauth_routes(oauth_provider, oauth))
    mcp = create_mcp_server(app.state, oauth_provider, oauth)
    mcp_http = mcp.streamable_http_app(
        streamable_http_path="/mcp", stateless_http=True, transport_security=transport_security(settings)
    )
    app.router.routes.append(Route("/mcp", endpoint=mcp_http))
    app.state.mcp = mcp
    return app


def check_forwarded_allow_ips(value: str | None) -> None:
    """`*` would trust `X-Forwarded-For` from anyone (and uvicorn then takes its leftmost, client-supplied entry), so
    every per-IP limit could be dodged by sending the header. List the reverse proxy's address instead."""
    if value is not None and "*" in [part.strip() for part in value.split(",")]:
        raise ConfigError("FORWARDED_ALLOW_IPS must list the reverse proxy's address, never '*'")


def run() -> None:
    check_forwarded_allow_ips(os.environ.get("FORWARDED_ALLOW_IPS"))
    # Single worker: SSE fan-out and rate limits live in process memory. uvicorn reads FORWARDED_ALLOW_IPS itself.
    uvicorn.run(create_app(), host="0.0.0.0", port=8080, workers=1, proxy_headers=True, server_header=False)  # noqa: S104
