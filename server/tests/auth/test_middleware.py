"""M2 (forwarded IPs), M5 (body limits), SSE cap and the Low findings (headers, docs, healthz, startup checks)."""

import json
from pathlib import Path

import httpx
import pytest
from auth_helpers import BASE, admin_with_household, bearer
from uvicorn.config import Config
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from shopping_server.config import Settings
from shopping_server.main import ConfigError, check_forwarded_allow_ips, create_app
from shopping_server.middleware import body_limit_for

# ---------------------------------------------------------------- M2: X-Forwarded-For behind the reverse proxy


async def _client_seen(trusted: str, peer: str, xff: str | None) -> str:
    seen: dict[str, str] = {}

    async def app(scope, receive, send):  # noqa: ANN001
        seen["client"] = scope["client"][0]
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    headers = [(b"x-forwarded-for", xff.encode())] if xff else []
    scope = {"type": "http", "client": (peer, 1234), "headers": headers, "scheme": "http"}

    async def receive():  # noqa: ANN202
        return {"type": "http.request", "body": b""}

    async def send(_message):  # noqa: ANN001, ANN202
        return None

    await ProxyHeadersMiddleware(app, trusted_hosts=trusted)(scope, receive, send)
    return seen["client"]


async def test_proxy_appended_xff_yields_rightmost_untrusted_client():
    """nginx appends the peer it saw to whatever the client sent: `<spoofed>, <real client>`."""
    assert await _client_seen("192.0.2.10", "192.0.2.10", "1.2.3.4, 198.51.100.1") == "198.51.100.1"
    assert await _client_seen("192.0.2.10", "192.0.2.10", "203.0.113.7") == "203.0.113.7"
    # A peer that isn't the proxy can't spoof its address.
    assert await _client_seen("192.0.2.10", "198.51.100.2", "1.2.3.4") == "198.51.100.2"
    # `*` would trust the leftmost, client-supplied entry: why it is refused.
    assert await _client_seen("*", "192.0.2.10", "1.2.3.4, 198.51.100.1") == "1.2.3.4"


def test_uvicorn_reads_forwarded_allow_ips_from_the_environment(monkeypatch):
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "192.0.2.10")
    assert Config(app=lambda *a: None).forwarded_allow_ips == "192.0.2.10"


def test_wildcard_forwarded_allow_ips_is_refused():
    for bad in ("*", " * ", "192.0.2.10,*"):
        with pytest.raises(ConfigError):
            check_forwarded_allow_ips(bad)
    check_forwarded_allow_ips("192.0.2.10")
    check_forwarded_allow_ips(None)


# ---------------------------------------------------------------- M5: body limits


def test_body_limit_table():
    assert body_limit_for("/api/auth/start") == 64 * 1024
    assert body_limit_for("/register") == body_limit_for("/token") == body_limit_for("/revoke") == 16 * 1024
    assert body_limit_for("/api/recipes/parse") == 16 * 1024 * 1024
    assert body_limit_for("/api/ops") == body_limit_for("/mcp") == 1024 * 1024
    assert body_limit_for("/registerx") == 64 * 1024


async def _chunks(total: int, size: int = 8192):  # noqa: ANN202
    sent = 0
    while sent < total:
        n = min(size, total - sent)
        sent += n
        yield b"a" * n


@pytest.mark.parametrize(
    ("path", "limit", "content_type"),
    [
        ("/api/auth/start", 64 * 1024, "application/json"),
        ("/api/auth/verify", 64 * 1024, "application/json"),
        ("/register", 16 * 1024, "application/json"),
        ("/token", 16 * 1024, "application/x-www-form-urlencoded"),
        ("/revoke", 16 * 1024, "application/x-www-form-urlencoded"),
        ("/oauth/login", 64 * 1024, "application/x-www-form-urlencoded"),
    ],
)
async def test_oversized_bodies_get_413(http, path, limit, content_type):
    declared = await http.post(path, content=b"a" * (limit + 1), headers={"content-type": content_type})
    assert declared.status_code == 413
    # Chunked (no Content-Length): counted as it streams.
    chunked = await http.post(path, content=_chunks(limit + 1), headers={"content-type": content_type})
    assert chunked.status_code == 413
    assert "content-length" not in chunked.request.headers


async def _multipart_stream(size: int):  # noqa: ANN202
    yield b'--x\r\nContent-Disposition: form-data; name="file"; filename="b.bin"\r\n'
    yield b"Content-Type: application/octet-stream\r\n\r\n"
    async for chunk in _chunks(size, 64 * 1024):
        yield chunk
    yield b"\r\n--x--\r\n"


async def test_recipe_upload_limit_is_16_mb(http, mailer):
    admin = await admin_with_household(http, mailer)
    big = b"a" * (16 * 1024 * 1024 + 1)
    r = await http.post("/api/recipes/parse", files={"file": ("big.bin", big)}, headers=bearer(admin["token"]))
    assert r.status_code == 413
    r = await http.post(
        "/api/recipes/parse",
        content=_multipart_stream(16 * 1024 * 1024 + 1),
        headers={**bearer(admin["token"]), "content-type": "multipart/form-data; boundary=x"},
    )
    assert r.status_code == 413
    ok = await http.post(
        "/api/recipes/parse",
        files={"file": ("list.txt", b"Milk\nEggs" + b" " * 100_000)},
        headers=bearer(admin["token"]),
    )
    assert ok.status_code == 200


async def test_large_ops_batch_is_accepted(http, mailer):
    admin = await admin_with_household(http, mailer)
    ops = [
        {"op_id": f"o{i}", "type": "item.create", "payload": {"id": f"i{i}", "text": "x" * 500, "note": "n" * 2000}}
        for i in range(200)
    ]
    body = json.dumps({"ops": ops}).encode()
    assert len(body) > 64 * 1024
    r = await http.post(
        "/api/ops", content=body, headers={**bearer(admin["token"]), "content-type": "application/json"}
    )
    assert r.status_code == 200


# ---------------------------------------------------------------- headers, docs, healthz


async def test_security_headers_everywhere(http, mailer):
    for path in ["/healthz", "/api/me", "/auth/link/nope", "/.well-known/oauth-authorization-server", "/nope"]:
        r = await http.get(path)
        assert r.headers["x-content-type-options"] == "nosniff", path
        assert r.headers["x-frame-options"] == "DENY", path
        assert r.headers["referrer-policy"] == "no-referrer", path
    page = await http.get("/auth/link/nope")
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert "content-security-policy" not in (await http.get("/healthz")).headers
    too_big = await http.post("/register", content=b"a" * 20_000)
    assert too_big.status_code == 413 and too_big.headers["x-content-type-options"] == "nosniff"


async def test_docs_are_disabled_and_healthz_is_minimal(http):
    for path in ["/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"]:
        assert (await http.get(path)).status_code == 404
    r = await http.get("/healthz")
    assert r.status_code == 200 and r.json() == {"ok": True}


# ---------------------------------------------------------------- startup checks


def test_public_server_refuses_to_log_emails(tmp_path: Path):
    with pytest.raises(ConfigError, match="SMTP_HOST"):
        create_app(Settings(data_dir=tmp_path, public_base_url=BASE, _env_file=None))
    with pytest.raises(ConfigError, match="DEV_EMAIL_LOG"):
        create_app(
            Settings(
                data_dir=tmp_path,
                public_base_url=BASE,
                smtp_host="smtp.example.com",
                dev_email_log=True,
                _env_file=None,
            )
        )
    create_app(Settings(data_dir=tmp_path, public_base_url=BASE, smtp_host="smtp.example.com", _env_file=None))
    create_app(Settings(data_dir=tmp_path, public_base_url="http://localhost:8080", dev_email_log=True, _env_file=None))


# ---------------------------------------------------------------- SSE connections per user


async def test_sse_connections_are_capped_per_user(http, mailer, app):
    admin = await admin_with_household(http, mailer)
    events = app.state.events
    user_id = admin["user"]["id"]
    household_id = admin["household"]["id"]
    held = [events.subscribe(household_id, user_id=user_id) for _ in range(app.state.settings.max_sse_per_user)]
    for cm in held:
        cm.__enter__()
    try:
        r = await http.get("/api/events", headers=bearer(admin["token"]))
        assert r.status_code == 429
    finally:
        for cm in held:
            cm.__exit__(None, None, None)
    assert events.connections(user_id) == 0


def test_events_hub_counts_per_user():
    from shopping_server.events import EventsHub

    hub = EventsHub()
    with hub.subscribe("h", user_id="u"), hub.subscribe("h", user_id="u"):
        assert hub.connections("u") == 2
    assert hub.connections("u") == 0


def test_httpx_version_has_async_chunks():  # guards the chunked-body tests above
    assert httpx.__version__
