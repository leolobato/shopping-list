"""Drives the OAuth flow (DCR → /authorize → login pages → consent → /token) and MCP calls in tests."""

import base64
import hashlib
import json
import re
import secrets
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
from auth_helpers import BASE, bearer, make_client, parse_email
from fastapi import FastAPI

from shopping_server.mailer import MemoryMailer

REDIRECT = "https://claude.ai/api/mcp/auth_callback"
MCP_URL = f"{BASE}/mcp"
MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    "MCP-Protocol-Version": "2025-06-18",
}


@dataclass
class Pkce:
    verifier: str
    challenge: str


def pkce() -> Pkce:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return Pkce(verifier, challenge)


def csrf_of(html: str) -> str:
    m = re.search(r'name="csrf" value="([^"]+)"', html)
    assert m, html
    return m.group(1)


def query(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


async def register(
    http: httpx.AsyncClient, redirect_uris: list[str] | None = None, *, auth_method: str | None = "none", **extra: Any
) -> dict[str, Any]:
    body: dict[str, Any] = {"redirect_uris": redirect_uris or [REDIRECT], "client_name": "Claude", **extra}
    if auth_method is not None:
        body["token_endpoint_auth_method"] = auth_method
    r = await http.post("/register", json=body)
    assert r.status_code == 201, r.text
    return r.json()


async def start_authorize(
    http: httpx.AsyncClient,
    client: dict[str, Any],
    challenge: str,
    *,
    redirect_uri: str = REDIRECT,
    state: str = "st4te",
    resource: str | None = MCP_URL,
) -> httpx.Response:
    params = {
        "response_type": "code",
        "client_id": client["client_id"],
        "redirect_uri": redirect_uri,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
    }
    if resource is not None:
        params["resource"] = resource
    return await http.get("/authorize", params=params)


async def login_with_code(browser: httpx.AsyncClient, mailer: MemoryMailer, login_url: str, email: str) -> str:
    """From `/oauth/login?req=…` through the emailed code; returns the consent page URL."""
    page = await browser.get(login_url)
    assert page.status_code == 200, page.text
    req = query(login_url)["req"]
    r = await browser.post("/oauth/login", data={"req": req, "csrf": csrf_of(page.text), "email": email})
    assert r.status_code == 303, r.text
    page = await browser.get(r.headers["location"])
    assert "Check your email" in page.text
    code = parse_email(mailer, email).code
    r = await browser.post("/oauth/login/code", data={"req": req, "csrf": csrf_of(page.text), "code": code})
    assert r.status_code == 303, r.text
    return r.headers["location"]


async def consent(browser: httpx.AsyncClient, consent_url: str, decision: str = "allow") -> str:
    """Answers the consent page; returns the redirect back to the client."""
    page = await browser.get(consent_url)
    assert page.status_code == 200, page.text
    r = await browser.post(
        "/oauth/consent", data={"req": query(consent_url)["req"], "csrf": csrf_of(page.text), "decision": decision}
    )
    assert r.status_code == 303, r.text
    return r.headers["location"]


async def token_request(http: httpx.AsyncClient, client: dict[str, Any], **form: str) -> httpx.Response:
    data = {"client_id": client["client_id"], **form}
    if client.get("client_secret"):
        data["client_secret"] = client["client_secret"]
    return await http.post("/token", data=data)


async def exchange_code(
    http: httpx.AsyncClient, client: dict[str, Any], code: str, verifier: str, redirect_uri: str = REDIRECT
) -> httpx.Response:
    return await token_request(
        http,
        client,
        grant_type="authorization_code",
        code=code,
        code_verifier=verifier,
        redirect_uri=redirect_uri,
        resource=MCP_URL,
    )


async def refresh(http: httpx.AsyncClient, client: dict[str, Any], refresh_token: str) -> httpx.Response:
    return await token_request(http, client, grant_type="refresh_token", refresh_token=refresh_token)


async def oauth_tokens(app: FastAPI, http: httpx.AsyncClient, mailer: MemoryMailer, email: str) -> dict[str, Any]:
    """Runs the whole flow for `email` in a fresh browser; returns the token response plus `client`."""
    client = await register(http)
    p = pkce()
    r = await start_authorize(http, client, p.challenge)
    assert r.status_code == 302, r.text
    async with make_client(app) as browser:
        consent_url = await login_with_code(browser, mailer, r.headers["location"], email)
        back = await consent(browser, consent_url)
    params = query(back)
    r = await exchange_code(http, client, params["code"], p.verifier)
    assert r.status_code == 200, r.text
    return {**r.json(), "client": client}


async def create_pat(http: httpx.AsyncClient, app_token: str, name: str = "OpenClaw") -> str:
    r = await http.post("/api/tokens", json={"name": name}, headers=bearer(app_token))
    assert r.status_code == 201, r.text
    return str(r.json()["token"])


def _sse_json(response: httpx.Response) -> dict[str, Any]:
    if response.headers.get("content-type", "").startswith("application/json"):
        return dict(response.json())
    data = [line[5:].strip() for line in response.text.splitlines() if line.startswith("data:")]
    assert data, response.text
    return dict(json.loads(data[-1]))


async def mcp_rpc(http: httpx.AsyncClient, token: str | None, method: str, params: dict[str, Any]) -> httpx.Response:
    headers = dict(MCP_HEADERS)
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    return await http.post("/mcp", headers=headers, json=body)


async def call_tool(http: httpx.AsyncClient, token: str, name: str, arguments: dict[str, Any] | None = None) -> dict:
    """Raw JSON-RPC `tools/call` (stateless Streamable HTTP); returns the `result` object."""
    r = await mcp_rpc(http, token, "tools/call", {"name": name, "arguments": arguments or {}})
    assert r.status_code == 200, r.text
    message = _sse_json(r)
    assert "result" in message, message
    return dict(message["result"])


def text_of(result: dict[str, Any]) -> str:
    return "\n".join(block["text"] for block in result["content"] if block["type"] == "text")
