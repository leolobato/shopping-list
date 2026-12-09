import asyncio

from auth_helpers import admin_with_household, bearer, sign_in
from sqlalchemy import select

from shopping_server.models import OAuthClient, OAuthRefreshToken, Session


async def test_pat_create_list_revoke(http, mailer):
    admin = await admin_with_household(http, mailer)
    r = await http.post("/api/tokens", json={"name": "OpenClaw"}, headers=bearer(admin["token"]))
    assert r.status_code == 201
    created = r.json()
    assert created["token"].startswith("pat_") and created["name"] == "OpenClaw"
    listed = (await http.get("/api/tokens", headers=bearer(admin["token"]))).json()
    assert [t["id"] for t in listed] == [created["id"]]
    assert "token" not in listed[0]  # shown once
    # The app session itself is not listed as a token.
    assert (await http.delete(f"/api/tokens/{created['id']}", headers=bearer(admin["token"]))).status_code == 204
    assert (await http.get("/api/tokens", headers=bearer(admin["token"]))).json() == []
    assert (await http.delete(f"/api/tokens/{created['id']}", headers=bearer(admin["token"]))).status_code == 404


async def test_pat_is_usable_as_bearer_until_revoked(http, mailer):
    admin = await admin_with_household(http, mailer)
    created = (await http.post("/api/tokens", json={"name": "cli"}, headers=bearer(admin["token"]))).json()
    pat = created["token"]
    r = await http.post(
        "/api/ops",
        json={"ops": [{"op_id": "o1", "type": "item.create", "payload": {"id": "i1", "text": "Eggs"}}]},
        headers=bearer(pat),
    )
    assert r.status_code == 200
    snap = (await http.get("/api/list", headers=bearer(pat))).json()
    assert [i["text"] for i in snap["items"]] == ["Eggs"]
    assert snap["items"][0]["created_by"] == admin["user"]["id"]
    listed = (await http.get("/api/tokens", headers=bearer(admin["token"]))).json()
    assert listed[0]["last_used_at"] is not None
    await http.delete(f"/api/tokens/{created['id']}", headers=bearer(admin["token"]))
    assert (await http.get("/api/list", headers=bearer(pat))).status_code == 401


async def test_cannot_list_or_revoke_someone_elses_pat(http, mailer):
    admin = await admin_with_household(http, mailer)
    created = (await http.post("/api/tokens", json={"name": "cli"}, headers=bearer(admin["token"]))).json()
    other = await sign_in(http, mailer, "eve@example.com")
    assert (await http.get("/api/tokens", headers=bearer(other["token"]))).json() == []
    assert (await http.delete(f"/api/tokens/{created['id']}", headers=bearer(other["token"]))).status_code == 404
    assert (await http.get("/api/list", headers=bearer(created["token"]))).status_code == 200


async def test_app_session_cannot_be_revoked_as_token(http, mailer, app):
    admin = await admin_with_household(http, mailer)
    async with app.state.session_factory() as s:
        session_id = await s.scalar(select(Session.id).where(Session.kind == "app"))
    assert (await http.delete(f"/api/tokens/{session_id}", headers=bearer(admin["token"]))).status_code == 404


async def test_connections_list_and_revoke(http, mailer, app):
    admin = await admin_with_household(http, mailer)
    other = await sign_in(http, mailer, "eve@example.com")
    assert (await http.get("/api/connections", headers=bearer(admin["token"]))).json() == []
    async with app.state.session_factory() as s, s.begin():
        s.add(OAuthClient(client_id="c1", client_name="Claude", redirect_uris_json="[]"))
        await s.flush()
        service = app.state.auth_service
        oauth_token = await service.issue_session(s, admin["user"]["id"], kind="oauth", client_id="c1")
        sid = await s.scalar(select(Session.id).where(Session.kind == "oauth"))
        s.add(OAuthRefreshToken(token_hash="rt", session_id=sid, expires_at=service._clock()))
    listed = (await http.get("/api/connections", headers=bearer(admin["token"]))).json()
    assert len(listed) == 1
    assert listed[0]["id"] == sid and listed[0]["client_name"] == "Claude" and listed[0]["client_id"] == "c1"
    # OAuth tokens are not accepted on /api (phase 4 accepts them on /mcp).
    assert (await http.get("/api/me", headers=bearer(oauth_token))).status_code == 401
    # Not visible to / revocable by other users.
    assert (await http.get("/api/connections", headers=bearer(other["token"]))).json() == []
    assert (await http.delete(f"/api/connections/{sid}", headers=bearer(other["token"]))).status_code == 404
    assert (await http.delete(f"/api/connections/{sid}", headers=bearer(admin["token"]))).status_code == 204
    assert (await http.get("/api/connections", headers=bearer(admin["token"]))).json() == []
    async with app.state.session_factory() as s:
        assert (await s.scalar(select(OAuthRefreshToken))).revoked_at is not None


async def test_tokens_require_auth(http):
    assert (await http.get("/api/tokens")).status_code == 401
    assert (await http.get("/api/connections")).status_code == 401


async def test_concurrent_list_traffic_with_several_pats(http, mailer, clock):
    admin = await admin_with_household(http, mailer)
    pats = [
        (await http.post("/api/tokens", json={"name": f"t{i}"}, headers=bearer(admin["token"]))).json()["token"]
        for i in range(5)
    ]
    clock.advance(minutes=2)  # every PAT needs a last_used_at write

    def ops(i):
        body = {"ops": [{"op_id": f"o{i}", "type": "item.create", "payload": {"id": f"i{i}", "text": f"x{i}"}}]}
        return http.post("/api/ops", json=body, headers=bearer(pats[i % 5]))

    calls = [ops(i) if i % 2 else http.get("/api/list", headers=bearer(pats[i % 5])) for i in range(30)]
    results = await asyncio.gather(*calls)
    assert {r.status_code for r in results} == {200}
    assert len((await http.get("/api/list", headers=bearer(pats[0]))).json()["items"]) == 15
