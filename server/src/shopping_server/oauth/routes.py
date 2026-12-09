"""OAuth endpoints served at the origin root (API surface → Infra).

Most come straight from the SDK's `create_auth_routes` (`/authorize`, `/register`). Three are replaced:
- `/.well-known/oauth-authorization-server`: the SDK's metadata omits `none` from the token endpoint auth methods
  (public clients are allowed here) and does not advertise RFC 9207 `iss` in authorization responses;
- `/token`: the SDK's handler, but with `HashedClientAuthenticator` (client secrets are stored hashed; the SDK's
  authenticator compares them in plaintext);
- `/revoke`: the SDK's request model requires a `client_secret` field, which public clients don't send.
Body sizes (16 KB on `/register`, `/token`, `/revoke`) and per-IP rates on `/register` and `/authorize` are enforced by
the app's middleware (`shopping_server.middleware`).
Protected-resource metadata (RFC 9728) is served at both `/.well-known/oauth-protected-resource/mcp` (the path-suffixed
form the SDK's `WWW-Authenticate` header points to) and the bare `/.well-known/oauth-protected-resource`.
"""

import base64
import binascii
import logging
from urllib.parse import unquote

from mcp.server.auth.handlers.metadata import MetadataHandler, ProtectedResourceMetadataHandler
from mcp.server.auth.handlers.token import TokenHandler
from mcp.server.auth.middleware.client_auth import AuthenticationError, ClientAuthenticator
from mcp.server.auth.provider import AccessToken, RefreshToken
from mcp.server.auth.routes import build_metadata, build_resource_metadata_url, cors_middleware, create_auth_routes
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.shared.auth import OAuthClientInformationFull, ProtectedResourceMetadata
from pydantic import AnyHttpUrl
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import BaseRoute, Route

from shopping_server.auth.tokens import hash_token, hashes_equal
from shopping_server.oauth.provider import ShoppingClient, ShoppingOAuthProvider

logger = logging.getLogger(__name__)

METADATA_PATH = "/.well-known/oauth-authorization-server"
PROTECTED_RESOURCE_PATH = "/.well-known/oauth-protected-resource"
CLIENT_AUTH_METHODS = ["none", "client_secret_post", "client_secret_basic"]
NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}


def auth_settings(provider: ShoppingOAuthProvider) -> AuthSettings:
    # Validated from strings so `AuthSettings` keeps a path-less issuer without a trailing slash: RFC 8414/9207
    # compare `issuer`/`iss` as exact strings, and the authorization response sends `iss=provider.issuer`.
    return AuthSettings.model_validate(
        {
            "issuer_url": provider.issuer,
            "resource_server_url": provider.resource_url,
            "client_registration_options": ClientRegistrationOptions(enabled=True),
            "revocation_options": RevocationOptions(enabled=True),
            # `load_access_token` reports every accepted token as issued for the MCP URL (checked at /authorize).
            "validate_token_resource": True,
        }
    )


def oauth_routes(provider: ShoppingOAuthProvider, settings: AuthSettings) -> list[BaseRoute]:
    """The OAuth endpoints, or none when `PUBLIC_BASE_URL` can't be an OAuth issuer (plain http on a non-loopback
    host, e.g. a LAN address): then the REST API and `/mcp` with personal access tokens keep working."""
    registration = settings.client_registration_options or ClientRegistrationOptions(enabled=True)
    try:
        sdk_routes = create_auth_routes(
            provider,
            issuer_url=settings.issuer_url,
            client_registration_options=registration,
            revocation_options=RevocationOptions(enabled=False),  # replaced below
        )
    except ValueError as exc:
        logger.warning("OAuth for MCP is disabled (%s): set PUBLIC_BASE_URL to an https URL", exc)
        return []
    replaced = {METADATA_PATH, "/token"}
    routes: list[BaseRoute] = [route for route in sdk_routes if getattr(route, "path", None) not in replaced]

    token_handler = TokenHandler(provider, HashedClientAuthenticator(provider))
    routes.append(
        Route(
            "/token", endpoint=cors_middleware(token_handler.handle, ["POST", "OPTIONS"]), methods=["POST", "OPTIONS"]
        )
    )

    metadata = build_metadata(
        settings.issuer_url,
        settings.service_documentation_url,
        registration,
        RevocationOptions(enabled=True),
    ).model_copy(
        update={
            "token_endpoint_auth_methods_supported": CLIENT_AUTH_METHODS,
            "revocation_endpoint_auth_methods_supported": CLIENT_AUTH_METHODS,
            "authorization_response_iss_parameter_supported": True,
        }
    )
    routes.append(
        Route(
            METADATA_PATH,
            endpoint=cors_middleware(MetadataHandler(metadata).handle, ["GET", "OPTIONS"]),
            methods=["GET", "OPTIONS"],
        )
    )

    assert settings.resource_server_url is not None
    resource_metadata = ProtectedResourceMetadata(
        resource=settings.resource_server_url,
        authorization_servers=[settings.issuer_url],
        resource_name="Shopping List",
    )
    resource_handler = cors_middleware(ProtectedResourceMetadataHandler(resource_metadata).handle, ["GET", "OPTIONS"])
    suffixed_path = AnyHttpUrl(str(build_resource_metadata_url(settings.resource_server_url))).path
    for path in dict.fromkeys([suffixed_path, PROTECTED_RESOURCE_PATH]):
        routes.append(Route(path or PROTECTED_RESOURCE_PATH, endpoint=resource_handler, methods=["GET", "OPTIONS"]))

    revoke = RevokeEndpoint(provider)
    routes.append(
        Route("/revoke", endpoint=cors_middleware(revoke.handle, ["POST", "OPTIONS"]), methods=["POST", "OPTIONS"])
    )
    return routes


class HashedClientAuthenticator(ClientAuthenticator):
    """Client authentication for /token and /revoke against the stored SHA-256 of the client secret.

    Same rules as the SDK's `ClientAuthenticator` (client_secret_basic / client_secret_post / none), but the presented
    secret is hashed and compared in constant time with `ShoppingClient.client_secret_hash`.
    """

    def __init__(self, provider: ShoppingOAuthProvider) -> None:
        super().__init__(provider)
        self._shopping_provider = provider

    async def authenticate_request(self, request: Request) -> OAuthClientInformationFull:
        form = await request.form()
        client_id = form.get("client_id")
        if not isinstance(client_id, str) or not client_id:
            raise AuthenticationError("Missing client_id")
        client = await self._shopping_provider.get_client(client_id)
        if client is None:
            raise AuthenticationError("Invalid client_id")

        method = client.token_endpoint_auth_method
        presented: str | None = None
        if method == "client_secret_basic":
            header = request.headers.get("Authorization", "")
            if not header.startswith("Basic "):
                raise AuthenticationError("Missing or invalid Basic authentication in Authorization header")
            try:
                basic_id, _, presented = base64.b64decode(header[6:]).decode("utf-8").partition(":")
            except (ValueError, UnicodeDecodeError, binascii.Error) as exc:
                raise AuthenticationError("Invalid Basic authentication header") from exc
            if unquote(basic_id) != client_id:
                raise AuthenticationError("Client ID mismatch in Basic auth")
            presented = unquote(presented)
        elif method == "client_secret_post":
            raw = form.get("client_secret")
            presented = raw if isinstance(raw, str) else None
        elif method != "none":
            raise AuthenticationError(f"Unsupported auth method: {method}")

        expected = client.client_secret_hash if isinstance(client, ShoppingClient) else None
        if method != "none" and not expected:
            raise AuthenticationError("Client is registered for secret-based authentication but has no stored secret")
        if expected:
            if not presented:
                raise AuthenticationError("Client secret is required")
            if not hashes_equal(hash_token(presented), expected):
                raise AuthenticationError("Invalid client_secret")
        return client


class RevokeEndpoint:
    """RFC 7009 token revocation that, unlike the SDK handler, accepts public clients without `client_secret`."""

    def __init__(self, provider: ShoppingOAuthProvider) -> None:
        self._provider = provider
        self._authenticator = HashedClientAuthenticator(provider)

    async def handle(self, request: Request) -> Response:
        try:
            client = await self._authenticator.authenticate_request(request)
        except AuthenticationError as exc:
            return JSONResponse(
                {"error": "invalid_client", "error_description": exc.message}, status_code=401, headers=NO_STORE
            )
        form = await request.form()
        token = form.get("token")
        if not isinstance(token, str) or not token:
            body = {"error": "invalid_request", "error_description": "token is required"}
            return JSONResponse(body, status_code=400, headers=NO_STORE)
        found: AccessToken | RefreshToken | None = await self._provider.load_access_token(token)
        if found is None:
            found = await self._provider.load_refresh_token(client, token)
        if found is not None and found.client_id == client.client_id:
            await self._provider.revoke_token(found)
        # RFC 7009 §2.2: unknown tokens also get 200.
        return Response(status_code=200, headers=NO_STORE)
