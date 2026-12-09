from auth_helpers import admin_with_household, bearer


async def test_aasa(http):
    r = await http.get("/.well-known/apple-app-site-association")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/json"
    assert r.json() == {
        "applinks": {
            "details": [
                {
                    "appIDs": ["TEAM123456.com.example.ShoppingList"],
                    "components": [{"/": "/auth/link/*"}, {"/": "/invite/*"}],
                }
            ]
        }
    }


async def test_invite_page(http, mailer):
    admin = await admin_with_household(http, mailer, "The <Smiths>")
    invite = (await http.post("/api/household/invites", headers=bearer(admin["token"]))).json()
    r = await http.get(f"/invite/{invite['code']}")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert "The &lt;Smiths&gt;" in r.text  # escaped
    assert invite["code"] in r.text
    assert f'href="{invite["url"]}"' in r.text
    assert "Open in Shopping List" in r.text
    assert r.headers["cache-control"] == "no-store"


async def test_invite_page_invalid_or_revoked(http, mailer):
    assert (await http.get("/invite/NOPE2345")).status_code == 404
    admin = await admin_with_household(http, mailer)
    code = (await http.post("/api/household/invites", headers=bearer(admin["token"]))).json()["code"]
    await http.delete(f"/api/household/invites/{code}", headers=bearer(admin["token"]))
    r = await http.get(f"/invite/{code}")
    assert r.status_code == 404
    assert "expired or was revoked" in r.text


async def test_unknown_link_page(http):
    r = await http.get("/auth/link/nope")
    assert r.status_code == 404
    assert "expired" in r.text.lower()
    assert r.headers["referrer-policy"] == "no-referrer"
