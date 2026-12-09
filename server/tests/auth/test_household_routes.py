import re

import pytest
from auth_helpers import ADMIN, BASE, admin_with_household, bearer, member_via_invite, sign_in

from shopping_server.services.household_service import DEFAULT_STAPLES

# ---------------------------------------------------------------- creation policy (D13)


async def test_admin_can_create_household_with_default_staples(http, mailer):
    admin = await admin_with_household(http, mailer, "Home")
    assert admin["household"]["name"] == "Home"
    h = (await http.get("/api/household", headers=bearer(admin["token"]))).json()
    assert h["id"] == admin["household"]["id"]
    assert h["settings"] == {"staples": DEFAULT_STAPLES, "llm_cleanup": False}
    assert DEFAULT_STAPLES == ["salt", "pepper", "black pepper", "kosher salt", "sea salt", "water", "ice"]
    assert [m["email"] for m in h["members"]] == [ADMIN]
    assert h["llm_available"] is False
    me = (await http.get("/api/me", headers=bearer(admin["token"]))).json()
    assert me["household"] == admin["household"]


async def test_non_admin_cannot_create_household_in_invite_mode(http, mailer):
    user = await sign_in(http, mailer, "alice@example.com")
    r = await http.post("/api/households", json={"name": "Mine"}, headers=bearer(user["token"]))
    assert r.status_code == 403


async def test_open_mode_lets_anyone_create(http, mailer, auth_settings):
    auth_settings.signup_mode = "open"
    user = await sign_in(http, mailer, "alice@example.com")
    r = await http.post("/api/households", json={"name": "Mine"}, headers=bearer(user["token"]))
    assert r.status_code == 201


async def test_cannot_create_second_household(http, mailer):
    admin = await admin_with_household(http, mailer)
    r = await http.post("/api/households", json={"name": "Other"}, headers=bearer(admin["token"]))
    assert r.status_code == 409


async def test_create_household_requires_auth_and_name(http, mailer):
    assert (await http.post("/api/households", json={"name": "x"})).status_code == 401
    admin = await sign_in(http, mailer, ADMIN)
    r = await http.post("/api/households", json={"name": "  "}, headers=bearer(admin["token"]))
    assert r.status_code == 422


async def test_llm_available_when_api_key_set(http, mailer, auth_settings):
    auth_settings.anthropic_api_key = "sk-test"
    admin = await admin_with_household(http, mailer)
    assert (await http.get("/api/household", headers=bearer(admin["token"]))).json()["llm_available"] is True


# ---------------------------------------------------------------- settings


async def test_patch_household(http, mailer):
    admin = await admin_with_household(http, mailer)
    r = await http.patch(
        "/api/household",
        json={"name": "Casa", "staples": [" Salt ", "salt", "olive  oil", ""], "llm_cleanup": True},
        headers=bearer(admin["token"]),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "Casa"
    assert body["settings"] == {"staples": ["Salt", "olive oil"], "llm_cleanup": True}
    # Partial update leaves other fields alone.
    r = await http.patch("/api/household", json={"llm_cleanup": False}, headers=bearer(admin["token"]))
    assert r.json()["name"] == "Casa" and r.json()["settings"]["staples"] == ["Salt", "olive oil"]


async def test_household_routes_need_a_household(http, mailer):
    user = await sign_in(http, mailer, "alice@example.com")
    for method, path in [
        ("GET", "/api/household"),
        ("PATCH", "/api/household"),
        ("POST", "/api/household/invites"),
        ("GET", "/api/household/invites"),
        ("POST", "/api/household/leave"),
    ]:
        r = await http.request(method, path, json={}, headers=bearer(user["token"]))
        assert r.status_code == 403, path


# ---------------------------------------------------------------- invites


async def test_invite_shape(http, mailer, clock):
    admin = await admin_with_household(http, mailer)
    r = await http.post("/api/household/invites", headers=bearer(admin["token"]))
    assert r.status_code == 201
    invite = r.json()
    assert re.fullmatch(r"[A-HJ-NP-Z2-9]{8}", invite["code"])
    assert invite["url"] == f"{BASE}/invite/{invite['code']}"
    assert invite["expires_at"].startswith("2026-01-08T12:00:00")
    listed = (await http.get("/api/household/invites", headers=bearer(admin["token"]))).json()
    assert [i["code"] for i in listed] == [invite["code"]]


async def test_join_with_invite_is_multi_use(http, mailer):
    admin = await admin_with_household(http, mailer)
    code = (await http.post("/api/household/invites", headers=bearer(admin["token"]))).json()["code"]
    for email in ["bob@example.com", "carol@example.com"]:
        user = await sign_in(http, mailer, email)
        r = await http.post(
            "/api/households/join",
            json={"invite_code": f" {code[:4]}-{code[4:].lower()} "},
            headers=bearer(user["token"]),
        )
        assert r.status_code == 200
        assert r.json() == admin["household"]
        # Joining the same household again is a no-op.
        r = await http.post("/api/households/join", json={"invite_code": code}, headers=bearer(user["token"]))
        assert r.status_code == 200
    members = (await http.get("/api/household", headers=bearer(admin["token"]))).json()["members"]
    assert {m["email"] for m in members} == {ADMIN, "bob@example.com", "carol@example.com"}


async def test_join_invalid_code(http, mailer):
    user = await sign_in(http, mailer, "bob@example.com")
    r = await http.post("/api/households/join", json={"invite_code": "NOPE2345"}, headers=bearer(user["token"]))
    assert r.status_code == 400


async def test_join_when_already_in_another_household_is_409(http, mailer, auth_settings):
    auth_settings.signup_mode = "open"
    admin = await admin_with_household(http, mailer)
    code = (await http.post("/api/household/invites", headers=bearer(admin["token"]))).json()["code"]
    other = await sign_in(http, mailer, "bob@example.com")
    await http.post("/api/households", json={"name": "Bob's"}, headers=bearer(other["token"]))
    r = await http.post("/api/households/join", json={"invite_code": code}, headers=bearer(other["token"]))
    assert r.status_code == 409
    # An invite on sign-in doesn't move an existing member either.
    again = await sign_in(http, mailer, "bob@example.com", invite_code=code)
    assert again["household"]["name"] == "Bob's"


async def test_invite_expires_after_seven_days(http, mailer, clock):
    admin = await admin_with_household(http, mailer)
    code = (await http.post("/api/household/invites", headers=bearer(admin["token"]))).json()["code"]
    clock.advance(days=7, seconds=1)
    user = await sign_in(http, mailer, "bob@example.com", invite_code=code)
    assert user["household"] is None
    r = await http.post("/api/households/join", json={"invite_code": code}, headers=bearer(user["token"]))
    assert r.status_code == 400
    assert (await http.get("/api/household/invites", headers=bearer(admin["token"]))).json() == []


async def test_revoke_invite(http, mailer):
    admin = await admin_with_household(http, mailer)
    code = (await http.post("/api/household/invites", headers=bearer(admin["token"]))).json()["code"]
    assert (await http.delete(f"/api/household/invites/{code}", headers=bearer(admin["token"]))).status_code == 204
    assert (await http.delete(f"/api/household/invites/{code}", headers=bearer(admin["token"]))).status_code == 404
    user = await sign_in(http, mailer, "bob@example.com")
    r = await http.post("/api/households/join", json={"invite_code": code}, headers=bearer(user["token"]))
    assert r.status_code == 400


async def test_cannot_revoke_other_households_invite(http, mailer, auth_settings):
    auth_settings.signup_mode = "open"
    admin = await admin_with_household(http, mailer)
    code = (await http.post("/api/household/invites", headers=bearer(admin["token"]))).json()["code"]
    other = await sign_in(http, mailer, "eve@example.com")
    await http.post("/api/households", json={"name": "Eve's"}, headers=bearer(other["token"]))
    assert (await http.delete(f"/api/household/invites/{code}", headers=bearer(other["token"]))).status_code == 404
    assert len((await http.get("/api/household/invites", headers=bearer(admin["token"]))).json()) == 1


# ---------------------------------------------------------------- members


async def test_remove_member(http, mailer):
    admin = await admin_with_household(http, mailer)
    bob = await member_via_invite(http, mailer, admin["token"], "bob@example.com")
    assert bob["household"] == admin["household"]
    r = await http.delete(f"/api/household/members/{bob['user']['id']}", headers=bearer(admin["token"]))
    assert r.status_code == 204
    assert (await http.get("/api/list", headers=bearer(bob["token"]))).status_code == 403
    assert (await http.get("/api/me", headers=bearer(bob["token"]))).json()["household"] is None
    members = (await http.get("/api/household", headers=bearer(admin["token"]))).json()["members"]
    assert [m["email"] for m in members] == [ADMIN]


async def test_remove_self_is_rejected(http, mailer):
    admin = await admin_with_household(http, mailer)
    r = await http.delete(f"/api/household/members/{admin['user']['id']}", headers=bearer(admin["token"]))
    assert r.status_code == 400


async def test_cannot_remove_member_of_other_household(http, mailer, auth_settings):
    auth_settings.signup_mode = "open"
    admin = await admin_with_household(http, mailer)
    other = await sign_in(http, mailer, "eve@example.com")
    await http.post("/api/households", json={"name": "Eve's"}, headers=bearer(other["token"]))
    r = await http.delete(f"/api/household/members/{admin['user']['id']}", headers=bearer(other["token"]))
    assert r.status_code == 404
    assert (await http.get("/api/me", headers=bearer(admin["token"]))).json()["household"] is not None


async def test_leave_household(http, mailer):
    admin = await admin_with_household(http, mailer)
    bob = await member_via_invite(http, mailer, admin["token"], "bob@example.com")
    assert (await http.post("/api/household/leave", headers=bearer(bob["token"]))).status_code == 204
    assert (await http.get("/api/household", headers=bearer(bob["token"]))).status_code == 403
    # Can join again later with a new invite.
    code = (await http.post("/api/household/invites", headers=bearer(admin["token"]))).json()["code"]
    r = await http.post("/api/households/join", json={"invite_code": code}, headers=bearer(bob["token"]))
    assert r.status_code == 200


@pytest.mark.parametrize("path", ["/api/household", "/api/list"])
async def test_cross_household_isolation(http, mailer, auth_settings, path):
    auth_settings.signup_mode = "open"
    admin = await admin_with_household(http, mailer, "Home")
    other = await sign_in(http, mailer, "eve@example.com")
    await http.post("/api/households", json={"name": "Eve's"}, headers=bearer(other["token"]))
    await http.post(
        "/api/ops",
        json={"ops": [{"op_id": "o1", "type": "item.create", "payload": {"id": "i1", "text": "Milk"}}]},
        headers=bearer(admin["token"]),
    )
    mine = (await http.get(path, headers=bearer(admin["token"]))).json()
    theirs = (await http.get(path, headers=bearer(other["token"]))).json()
    assert mine != theirs
    if path == "/api/list":
        assert [i["text"] for i in mine["items"]] == ["Milk"] and theirs["items"] == []
    else:
        assert theirs["name"] == "Eve's" and [m["email"] for m in theirs["members"]] == ["eve@example.com"]
