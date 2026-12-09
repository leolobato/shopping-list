import base64
import gzip
import json
import os
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from shopping_server.recipes import Ingredient, make_fetcher
from shopping_server.recipes.archive import cleanup_old
from shopping_server.recipes.safe_fetch import UnsafeURL, safe_fetch
from shopping_server.services import recipe_service
from shopping_server.services.recipe_service import RecipeService

PAPRIKA = {
    "name": "Pancakes",
    "ingredients": "2 cups flour\n1 cup milk\n1 tsp salt\n",
    "source_url": "https://example.com/pancakes",
}
TEXT = "Soup\nIngredients\n2 carrots\n1 onion\nsalt to taste\n"


def paprika_bytes() -> bytes:
    return gzip.compress(json.dumps(PAPRIKA).encode())


@pytest.fixture(autouse=True)
async def seed_staples(env: Any) -> None:
    # The conftest inserts bare households; create_household seeds these defaults in real use.
    await env.app.state.household_service.update_household(env.hid, staples=["salt", "pepper", "water"])


async def test_parse_multipart_paprika_file(client: httpx.AsyncClient) -> None:
    r = await client.post("/api/recipes/parse", files=[("file", ("p.paprikarecipe", paprika_bytes()))])
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "Pancakes"
    assert body["source_url"] == "https://example.com/pancakes"
    by_name = {i["name"]: i for i in body["ingredients"]}
    assert by_name["Flour"]["note"] == "2 cups"
    assert by_name["Salt"]["is_staple"] is True and by_name["Salt"]["include"] is False
    assert by_name["Milk"]["include"] is True


async def test_parse_json_text_and_file_b64(client: httpx.AsyncClient) -> None:
    r = await client.post("/api/recipes/parse", json={"text": TEXT})
    assert r.status_code == 200 and r.json()["name"] == "Soup"
    b64 = base64.b64encode(paprika_bytes()).decode()
    r = await client.post("/api/recipes/parse", json={"file_b64": b64, "file_name": "x.paprikarecipe"})
    assert r.status_code == 200 and r.json()["name"] == "Pancakes"


async def test_preview_then_edited_import(client: httpx.AsyncClient) -> None:
    preview = (await client.post("/api/recipes/parse", json={"text": TEXT})).json()
    chosen = [{"name": i["name"], "note": i["note"]} for i in preview["ingredients"] if i["include"]]
    chosen[0]["name"] = "Baby carrots"
    r = await client.post(
        "/api/recipes/import",
        json={"op_id": "op-1", "group_id": "g-1", "name": preview["name"], "source_url": None, "ingredients": chosen},
    )
    assert r.status_code == 200
    out = r.json()
    assert out["group_id"] == "g-1" and out["item_count"] == 2 and out["seq"] == 1
    snap = (await client.get("/api/list")).json()
    assert [g["name"] for g in snap["groups"]] == ["Soup"] and snap["groups"][0]["source"] == "recipe"
    assert sorted(i["text"] for i in snap["items"]) == ["Baby carrots", "Onion"]
    assert all(i["group_id"] == "g-1" for i in snap["items"])


async def test_duplicate_op_id_returns_same_result(client: httpx.AsyncClient) -> None:
    payload = {
        "op_id": "op-d",
        "group_id": "g-d",
        "name": "",
        "ingredients": [{"name": "A"}, {"name": "B", "note": "x"}],
    }
    first = (await client.post("/api/recipes/import", json=payload)).json()
    second = (await client.post("/api/recipes/import", json=payload)).json()
    assert first == second == {"group_id": "g-d", "item_count": 2, "seq": 1}
    snap = (await client.get("/api/list")).json()
    assert len(snap["groups"]) == 1 and len(snap["items"]) == 2
    assert snap["groups"][0]["name"] == "Recipe"


async def test_import_validation_errors(client: httpx.AsyncClient) -> None:
    r = await client.post("/api/recipes/import", json={"group_id": "g", "ingredients": []})
    assert r.status_code == 422
    r = await client.post("/api/recipes/import", json={"op_id": "o", "group_id": "g", "ingredients": []})
    assert r.status_code == 422


async def test_raw_import_skips_staples(client: httpx.AsyncClient) -> None:
    r = await client.post("/api/recipes/import", json={"text": TEXT, "op_id": "raw-1", "group_id": "g-raw"})
    assert r.status_code == 200 and r.json()["item_count"] == 2
    again = await client.post("/api/recipes/import", json={"text": TEXT, "op_id": "raw-1", "group_id": "g-raw"})
    assert again.json() == r.json()
    r = await client.post("/api/recipes/import", data={"text": TEXT})  # multipart/form, ids generated
    assert r.status_code == 200 and r.json()["item_count"] == 2
    snap = (await client.get("/api/list")).json()
    assert "Salt" not in {i["text"] for i in snap["items"]} and len(snap["groups"]) == 2


LIST_TEXT = "Weekend:\n☐ Milk\n☐ Salt\n- [x] free-range Eggs, 12\n"


async def test_parse_plain_list(client: httpx.AsyncClient) -> None:
    r = await client.post("/api/recipes/parse", json={"text": LIST_TEXT})
    assert r.status_code == 200
    body = r.json()
    assert body["kind"] == "list" and body["name"] == "Weekend" and body["source_url"] is None
    assert body["ingredients"] == [
        {"name": n, "note": None, "raw": n, "is_staple": False, "include": True}
        for n in ("Milk", "Salt", "free-range Eggs, 12")
    ]
    assert (await client.post("/api/recipes/parse", json={"text": TEXT})).json()["kind"] == "recipe"


async def test_parse_plain_list_skips_llm(env: Any, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    env.app.state.settings.anthropic_api_key = "key"
    await env.app.state.household_service.update_household(env.hid, llm_cleanup=True)

    async def fake(lines: list[str], *, api_key: str) -> list[Ingredient] | None:
        raise AssertionError("LLM cleanup must not run for plain lists")

    monkeypatch.setattr(recipe_service, "llm_cleanup", fake)
    r = await client.post("/api/recipes/parse", json={"text": "Milk\nBread"})
    assert r.status_code == 200 and [i["name"] for i in r.json()["ingredients"]] == ["Milk", "Bread"]


async def test_raw_import_of_a_list_keeps_every_line(client: httpx.AsyncClient) -> None:
    r = await client.post("/api/recipes/import", data={"text": LIST_TEXT, "op_id": "l-1", "group_id": "g-list"})
    assert r.status_code == 200 and r.json()["item_count"] == 3
    snap = (await client.get("/api/list")).json()
    assert [(g["name"], g["source"]) for g in snap["groups"]] == [("Weekend", "manual")]
    assert sorted(i["text"] for i in snap["items"]) == ["Milk", "Salt", "free-range Eggs, 12"]
    assert all(i["note"] is None for i in snap["items"])


async def test_raw_import_of_quantities_is_a_list_and_keeps_staples(client: httpx.AsyncClient) -> None:
    text = "# Groceries\n2 eggs\n1.5 kg flour\n3 apples\nSalt"
    r = await client.post("/api/recipes/import", json={"text": text, "op_id": "q-1", "group_id": "g-q"})
    assert r.status_code == 200 and r.json()["item_count"] == 4
    snap = (await client.get("/api/list")).json()
    assert [(g["name"], g["source"]) for g in snap["groups"]] == [("Groceries", "manual")]
    assert sorted(i["text"] for i in snap["items"]) == ["1.5 kg flour", "2 eggs", "3 apples", "Salt"]


async def test_raw_import_retry_adds_nothing_even_if_the_parse_changed(client: httpx.AsyncClient) -> None:
    first = await client.post("/api/recipes/import", json={"text": "Milk\nEggs", "op_id": "r-1", "group_id": "g-r"})
    assert first.status_code == 200 and first.json() == {"group_id": "g-r", "item_count": 2, "seq": 1}
    # The retry would parse differently (e.g. a page that changed): the existing group is returned as it is.
    again = await client.post(
        "/api/recipes/import", json={"text": "Milk\nEggs\nBread", "op_id": "r-1", "group_id": "g-r"}
    )
    assert again.status_code == 200 and again.json() == first.json()
    snap = (await client.get("/api/list")).json()
    assert len(snap["groups"]) == 1 and sorted(i["text"] for i in snap["items"]) == ["Eggs", "Milk"]


async def test_raw_import_retry_without_group_id_reuses_the_group(client: httpx.AsyncClient) -> None:
    first = await client.post("/api/recipes/import", data={"text": "Milk\nEggs", "op_id": "only-op"})
    assert first.status_code == 200
    group_id = first.json()["group_id"]
    again = await client.post("/api/recipes/import", data={"text": "Milk\nEggs\nBread", "op_id": "only-op"})
    assert again.status_code == 200 and again.json() == first.json() == {
        "group_id": group_id,
        "item_count": 2,
        "seq": 1,
    }
    snap = (await client.get("/api/list")).json()
    assert [g["id"] for g in snap["groups"]] == [group_id] and len(snap["items"]) == 2


async def test_raw_import_group_id_without_op_id_is_422(client: httpx.AsyncClient) -> None:
    r = await client.post("/api/recipes/import", json={"text": "Milk\nEggs", "group_id": "g-x"})
    assert r.status_code == 422 and "op_id" in r.json()["detail"]
    assert (await client.get("/api/list")).json()["groups"] == []


async def test_edited_list_import_uses_kind(client: httpx.AsyncClient) -> None:
    payload = {"op_id": "op-l", "group_id": "g-l", "name": " ", "kind": "list", "ingredients": [{"name": "Salt"}]}
    r = await client.post("/api/recipes/import", json=payload)
    assert r.status_code == 200
    snap = (await client.get("/api/list")).json()
    assert [(g["name"], g["source"]) for g in snap["groups"]] == [("Shared List", "manual")]
    r = await client.post("/api/recipes/import", json={**payload, "op_id": "op-bad", "kind": "other"})
    assert r.status_code == 422


async def test_raw_import_multipart_file(client: httpx.AsyncClient) -> None:
    r = await client.post("/api/recipes/import", files=[("file", ("p.paprikarecipe", paprika_bytes()))])
    assert r.status_code == 200 and r.json()["item_count"] == 2


async def test_llm_path_and_fallback(env: Any, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    env.app.state.settings.anthropic_api_key = "key"
    calls: list[list[str]] = []
    result: list[Ingredient] | None = [Ingredient("Cleaned flour", "2 cups", "2 cups flour")]

    async def fake(lines: list[str], *, api_key: str) -> list[Ingredient] | None:
        calls.append(lines)
        return result

    monkeypatch.setattr(recipe_service, "llm_cleanup", fake)
    body = {"text": TEXT}

    # Household flag off: not called.
    assert (await client.post("/api/recipes/parse", json=body)).json()["ingredients"][0]["name"] == "Carrots"
    assert calls == []

    await env.app.state.household_service.update_household(env.hid, llm_cleanup=True)
    out = (await client.post("/api/recipes/parse", json=body)).json()
    assert [i["name"] for i in out["ingredients"]] == ["Cleaned flour"] and len(calls) == 1

    result = None
    out = (await client.post("/api/recipes/parse", json=body)).json()
    assert out["ingredients"][0]["name"] == "Carrots" and len(calls) == 2

    env.app.state.settings.anthropic_api_key = None
    await client.post("/api/recipes/parse", json=body)
    assert len(calls) == 2


async def test_custom_household_staples(env: Any, client: httpx.AsyncClient) -> None:
    await env.app.state.household_service.update_household(env.hid, staples=["onion"])
    out = (await client.post("/api/recipes/parse", json={"text": TEXT})).json()
    by = {i["name"]: i["include"] for i in out["ingredients"]}
    assert by["Onion"] is False and by["Carrots"] is True


async def test_nothing_usable_is_422(client: httpx.AsyncClient) -> None:
    for path in ("parse", "import"):
        # Plain text is a list now; only list markers (or blank lines) is nothing at all.
        r = await client.post(f"/api/recipes/{path}", json={"text": "- \n☐\n\n"})
        assert r.status_code == 422 and "Nothing to add" in r.json()["detail"]
        r = await client.post(f"/api/recipes/{path}", json={})
        assert r.status_code == 422


async def test_oversized_is_413(client: httpx.AsyncClient) -> None:
    big = b"x" * (15 * 1024 * 1024 + 1)
    r = await client.post("/api/recipes/parse", files=[("file", ("big.bin", big))])
    assert r.status_code == 413
    r = await client.post("/api/recipes/import", json={"text": "a" * (15 * 1024 * 1024 + 1)})
    assert r.status_code == 413


async def test_archive_off_by_default(client: httpx.AsyncClient, settings) -> None:  # noqa: ANN001
    assert (await client.post("/api/recipes/parse", json={"text": TEXT})).status_code == 200
    assert not (settings.data_dir / "imports").exists()


async def test_archive_written(env: Any, client: httpx.AsyncClient, settings) -> None:  # noqa: ANN001
    settings.import_archive = True
    await client.post(
        "/api/recipes/parse",
        data={"text": TEXT, "url": "https://example.com/x"},
        files=[("file", ("../p.paprikarecipe", paprika_bytes()))],
    )
    folders = list((settings.data_dir / "imports").iterdir())
    assert len(folders) == 1
    names = {p.name for p in folders[0].iterdir()}
    assert {"text.txt", "url.txt", "meta.json"} <= names and any(n.endswith("p.paprikarecipe") for n in names)
    meta = json.loads((folders[0] / "meta.json").read_text())
    assert meta["household_id"] == "h1" and meta["source"] == "file" and "timestamp" in meta


async def test_archive_failure_does_not_break_request(client: httpx.AsyncClient, settings) -> None:  # noqa: ANN001
    settings.import_archive = True
    (settings.data_dir / "imports").write_text("a file, not a directory")
    r = await client.post("/api/recipes/parse", json={"text": TEXT})
    assert r.status_code == 200


def test_cleanup_old_folders(tmp_path: Path) -> None:
    root = tmp_path / "imports"
    old, fresh = root / "old", root / "fresh"
    old.mkdir(parents=True)
    fresh.mkdir()
    stale = time.time() - 15 * 86400
    os.utime(old, (stale, stale))
    assert cleanup_old(tmp_path) == 1
    assert not old.exists() and fresh.exists()


async def test_startup_runs_cleanup(settings) -> None:  # noqa: ANN001
    from shopping_server.main import create_app

    old = settings.data_dir / "imports" / "old"
    old.mkdir(parents=True)
    stale = time.time() - 20 * 86400
    os.utime(old, (stale, stale))
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        pass
    assert not old.exists()


# --------------------------------------------------------------------------- SSRF


async def resolve_loopback(_host: str) -> list[str]:
    return ["127.0.0.1"]


async def resolve_public(_host: str) -> list[str]:
    return ["93.184.216.34"]


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://10.0.0.5/admin",
        "http://192.168.1.1/",
        "http://169.254.169.254/latest",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://0.0.0.0/",
        "http://224.0.0.1/",
        "http://example.com:8080/",
        "ftp://example.com/",
    ],
)
async def test_ssrf_blocked_literals(url: str) -> None:
    with pytest.raises(UnsafeURL):
        await safe_fetch(url, resolver=resolve_public)


async def test_ssrf_hostname_resolving_to_loopback() -> None:
    with pytest.raises(UnsafeURL):
        await safe_fetch("https://sneaky.example.com/", resolver=resolve_loopback)


async def test_ssrf_any_resolved_address_private() -> None:
    async def mixed(_host: str) -> list[str]:
        return ["93.184.216.34", "10.1.1.1"]

    with pytest.raises(UnsafeURL):
        await safe_fetch("https://mixed.example.com/", resolver=mixed)


async def test_ssrf_redirect_to_private_blocked() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(302, headers={"location": "http://192.168.0.10/secret"})

    with pytest.raises(UnsafeURL):
        await safe_fetch("https://example.com/r", transport=httpx.MockTransport(handler), resolver=resolve_public)
    assert seen == ["https://example.com/r"]


async def test_redirect_to_public_followed_and_limited() -> None:
    def ok(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/a":
            return httpx.Response(301, headers={"location": "/b"})
        return httpx.Response(200, text="hello")

    transport = httpx.MockTransport(ok)
    assert await safe_fetch("https://example.com/a", transport=transport, resolver=resolve_public) == "hello"

    def loop(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "/again"})

    with pytest.raises(UnsafeURL, match="redirects"):
        await safe_fetch("https://example.com/x", transport=httpx.MockTransport(loop), resolver=resolve_public)


async def test_route_url_to_private_ip_is_422(env: Any, client: httpx.AsyncClient) -> None:
    env.app.state.recipe_service = RecipeService(
        env.app.state.list_service, env.app.state.household_service, env.app.state.settings, make_fetcher()
    )
    r = await client.post("/api/recipes/parse", json={"url": "http://127.0.0.1:8080/admin"})
    # Generic text: no internal address, host or exception string goes back to the client.
    assert r.status_code == 422 and r.json()["detail"] == "Couldn't fetch that page."


async def test_raw_multipart_import_with_ids_is_idempotent(client: httpx.AsyncClient) -> None:
    """The iOS outbox drain posts raw shares as multipart with op_id/group_id form fields."""
    form = {"op_id": "outbox-1", "group_id": "g-outbox"}
    files = [("file", ("p.paprikarecipe", paprika_bytes()))]
    first = await client.post("/api/recipes/import", data=form, files=files)
    assert first.status_code == 200 and first.json()["group_id"] == "g-outbox"
    again = await client.post("/api/recipes/import", data=form, files=files)
    assert again.json() == first.json()
    snap = (await client.get("/api/list")).json()
    assert [g["id"] for g in snap["groups"]] == ["g-outbox"]
