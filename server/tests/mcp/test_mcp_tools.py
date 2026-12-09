import asyncio
import json
from pathlib import Path

import pytest
from auth_helpers import admin_with_household, bearer, member_via_invite, sign_in
from oauth_helpers import call_tool, create_pat, mcp_rpc, text_of

from shopping_server.recipes import make_fetcher
from shopping_server.services.recipe_service import RecipeService

FIXTURES = Path(__file__).parent.parent / "fixtures" / "recipes"


@pytest.fixture
async def admin(http, mailer) -> dict:
    return await admin_with_household(http, mailer, name="Casa")


@pytest.fixture
async def pat(http, admin) -> str:
    return await create_pat(http, admin["token"])


async def tool(http, pat, name, args=None) -> dict:
    result = await call_tool(http, pat, name, args)
    assert result["isError"] is False, text_of(result)
    return result


async def tool_error(http, pat, name, args=None) -> str:
    result = await call_tool(http, pat, name, args)
    assert result["isError"] is True, result
    return text_of(result)


async def api_list(http, admin) -> dict:
    return (await http.get("/api/list", headers=bearer(admin["token"]))).json()


# ---------------------------------------------------------------------------- tools/list


async def test_tools_are_listed_with_annotations(http, pat):
    r = await mcp_rpc(http, pat, "tools/list", {})
    assert r.status_code == 200
    data = [line[5:] for line in r.text.splitlines() if line.startswith("data:")][-1]
    tools = {t["name"]: t for t in json.loads(data)["result"]["tools"]}
    assert set(tools) == {
        "get_list",
        "add_items",
        "check_items",
        "uncheck_items",
        "update_item",
        "remove_items",
        "create_group",
        "rename_group",
        "delete_group",
        "clear_completed",
        "add_recipe",
    }
    assert tools["get_list"]["annotations"]["readOnlyHint"] is True
    for name in ("remove_items", "delete_group", "clear_completed"):
        assert tools[name]["annotations"]["destructiveHint"] is True, name
    for name in ("check_items", "uncheck_items"):
        assert tools[name]["annotations"]["idempotentHint"] is True, name
    assert tools["add_items"]["annotations"]["destructiveHint"] is False
    assert all(t["description"] for t in tools.values())
    assert tools["add_items"]["inputSchema"]["required"] == ["items"]


# ---------------------------------------------------------------------------- get_list / add_items


async def test_get_list_renders_root_then_groups(http, pat, admin):
    assert text_of(await tool(http, pat, "get_list")) == "The shopping list is empty."
    await tool(http, pat, "add_items", {"items": [{"text": "Milk"}]})
    await tool(http, pat, "add_recipe", {"name": "Pasta night", "ingredients": "500 g pasta\n1 can tomato sauce"})
    await tool(http, pat, "check_items", {"items": ["pasta"]})

    result = await tool(http, pat, "get_list", {"include_completed": True})
    assert text_of(result) == (
        "Root:\n- [ ] Milk\nPasta night (recipe):\n- [ ] Tomato sauce — 1 can\n- [x] Pasta — 500 g"
    )
    structured = result["structuredContent"]
    assert [i["text"] for i in structured["root"]] == ["Milk"]
    assert structured["groups"][0]["name"] == "Pasta night"
    assert structured["groups"][0]["source"] == "recipe"
    assert {i["text"]: i["checked"] for i in structured["groups"][0]["items"]} == {"Tomato sauce": False, "Pasta": True}

    hidden = text_of(await tool(http, pat, "get_list"))
    assert hidden == "Root:\n- [ ] Milk\nPasta night (recipe):\n- [ ] Tomato sauce — 1 can\n(1 completed item hidden)"


async def test_add_items_to_root_and_to_new_or_existing_group(http, pat, admin):
    result = await tool(http, pat, "add_items", {"items": [{"text": "Milk", "note": "2 l"}, {"text": "Eggs"}]})
    assert text_of(result) == "Added 2 items to the list: Milk (2 l), Eggs."
    assert result["structuredContent"]["group"] is None

    result = await tool(http, pat, "add_items", {"items": [{"text": "Baguette"}], "group": "Bakery"})
    assert text_of(result) == 'Added 1 item to the new group "Bakery": Baguette.'
    group_id = result["structuredContent"]["group"]["id"]

    # Exact (case-insensitive) name or id reuses the group; no fuzzy match when creating.
    result = await tool(http, pat, "add_items", {"items": [{"text": "Croissant"}], "group": "bakery"})
    assert result["structuredContent"]["group"] == {"id": group_id, "name": "Bakery", "created": False}
    await tool(http, pat, "add_items", {"items": [{"text": "Rye"}], "group": group_id})
    result = await tool(http, pat, "add_items", {"items": [{"text": "Flour"}], "group": "Bake"})
    assert result["structuredContent"]["group"]["created"] is True

    listing = await api_list(http, admin)
    assert sorted(g["name"] for g in listing["groups"]) == ["Bake", "Bakery"]
    bakery = next(g for g in listing["groups"] if g["name"] == "Bakery")
    assert bakery["source"] == "mcp"
    assert sorted(i["text"] for i in listing["items"] if i["group_id"] == group_id) == ["Baguette", "Croissant", "Rye"]
    milk = next(i for i in listing["items"] if i["text"] == "Milk")
    assert milk["note"] == "2 l" and milk["group_id"] is None


async def test_add_items_validates_arguments_before_writing(http, pat, admin):
    message = await tool_error(http, pat, "add_items", {"items": []})
    assert "items" in message
    args = {"items": [{"text": "Milk"}, {"text": "   "}], "group": "Dairy"}
    await tool_error(http, pat, "add_items", args)
    listing = await api_list(http, admin)
    assert listing["items"] == [] and listing["groups"] == []


async def test_tool_write_publishes_seq_to_live_subscribers(app, http, pat, admin):
    household_id = admin["household"]["id"]
    before = (await api_list(http, admin))["seq"]
    with app.state.events.subscribe(household_id) as queue:
        result = await tool(http, pat, "add_items", {"items": [{"text": "Apples"}]})
        seq = await asyncio.wait_for(queue.get(), 1)
    assert seq == before + 1 == result["structuredContent"]["seq"]


async def test_each_call_uses_fresh_op_ids(http, pat, admin):
    await tool(http, pat, "add_items", {"items": [{"text": "Milk"}]})
    await tool(http, pat, "add_items", {"items": [{"text": "Milk"}]})
    assert [i["text"] for i in (await api_list(http, admin))["items"]] == ["Milk", "Milk"]


# ---------------------------------------------------------------------------- check / uncheck / name resolution


async def test_check_and_uncheck_by_name_prefix_or_id(http, pat, admin):
    added = await tool(http, pat, "add_items", {"items": [{"text": "Whole milk"}, {"text": "Eggs"}, {"text": "Bread"}]})
    bread_id = added["structuredContent"]["items"][2]["id"]
    result = await tool(http, pat, "check_items", {"items": ["whole MILK", "egg", bread_id]})
    assert text_of(result) == "Checked off: Whole milk, Eggs, Bread."
    assert all(i["checked_at"] for i in (await api_list(http, admin))["items"])
    # Checking again is harmless.
    await tool(http, pat, "check_items", {"items": ["Eggs"]})

    result = await tool(http, pat, "uncheck_items", {"items": ["eggs"]})
    assert text_of(result) == "Unchecked: Eggs."
    states = {i["text"]: bool(i["checked_at"]) for i in (await api_list(http, admin))["items"]}
    assert states == {"Whole milk": True, "Eggs": False, "Bread": True}


async def test_ambiguous_name_lists_candidates_and_changes_nothing(http, pat, admin):
    await tool(http, pat, "add_items", {"items": [{"text": "Milk"}]})
    await tool(http, pat, "add_items", {"items": [{"text": "Milk"}], "group": "Party"})
    await tool(http, pat, "add_items", {"items": [{"text": "Oat milk"}, {"text": "Eggs"}]})

    message = await tool_error(http, pat, "check_items", {"items": ["milk", "eggs"]})
    assert '"milk" matches 2 items' in message
    assert "(in Root, id " in message and "(in Party, id " in message
    assert not any(i["checked_at"] for i in (await api_list(http, admin))["items"])

    message = await tool_error(http, pat, "remove_items", {"items": ["cheese"]})
    assert 'No item matches "cheese".' in message

    # "milk" contained in two names but exact match wins over "Oat milk"; prefix "oat" is unique.
    await tool(http, pat, "check_items", {"items": ["oat"]})


async def test_check_prefers_the_duplicate_whose_state_changes(http, pat, admin):
    added = await tool(http, pat, "add_items", {"items": [{"text": "Milk"}, {"text": "Milk"}]})
    first, second = (i["id"] for i in added["structuredContent"]["items"])
    await tool(http, pat, "check_items", {"items": [first]})
    result = await tool(http, pat, "check_items", {"items": ["milk"]})  # the unchecked one
    assert result["structuredContent"]["items"][0]["id"] == second
    await tool(http, pat, "uncheck_items", {"items": [first]})
    result = await tool(http, pat, "uncheck_items", {"items": ["milk"]})  # the checked one
    assert result["structuredContent"]["items"][0]["id"] == second
    assert not any(i["checked_at"] for i in (await api_list(http, admin))["items"])


# ---------------------------------------------------------------------------- update / remove


async def test_update_item_text_note_and_group(http, pat, admin):
    await tool(http, pat, "add_items", {"items": [{"text": "Milk", "note": "1 l"}]})
    await tool(http, pat, "add_items", {"items": [{"text": "Butter"}], "group": "Dairy"})

    result = await tool(http, pat, "update_item", {"item": "milk", "text": "Oat milk", "note": "2 l", "group": "dairy"})
    assert text_of(result) == 'Updated "Milk": renamed to "Oat milk", note set to "2 l", moved to "Dairy".'
    listing = await api_list(http, admin)
    dairy = listing["groups"][0]["id"]
    oat = next(i for i in listing["items"] if i["text"] == "Oat milk")
    butter = next(i for i in listing["items"] if i["text"] == "Butter")
    assert oat["note"] == "2 l" and oat["group_id"] == dairy and oat["position"] > butter["position"]

    result = await tool(http, pat, "update_item", {"item": "oat milk", "note": "", "group": ""})
    assert text_of(result) == 'Updated "Oat milk": note removed, moved to the root.'
    oat = next(i for i in (await api_list(http, admin))["items"] if i["text"] == "Oat milk")
    assert oat["note"] is None and oat["group_id"] is None

    assert "Nothing to change" in await tool_error(http, pat, "update_item", {"item": "oat milk"})
    assert 'No group matches "Frozen"' in await tool_error(http, pat, "update_item", {"item": "oat", "group": "Frozen"})
    result = await tool(http, pat, "update_item", {"item": "oat", "text": "Oat milk"})
    assert "nothing changed" in text_of(result)


async def test_remove_items(http, pat, admin):
    await tool(http, pat, "add_items", {"items": [{"text": "Milk"}, {"text": "Eggs"}]})
    result = await tool(http, pat, "remove_items", {"items": ["milk"]})
    assert text_of(result) == "Removed: Milk."
    assert [i["text"] for i in (await api_list(http, admin))["items"]] == ["Eggs"]


# ---------------------------------------------------------------------------- groups


async def test_group_tools(http, pat, admin):
    result = await tool(http, pat, "create_group", {"name": "Bakery"})
    assert text_of(result) == 'Created the group "Bakery".'
    result = await tool(http, pat, "create_group", {"name": "bakery"})
    assert text_of(result) == 'A group named "Bakery" already exists.'
    assert len((await api_list(http, admin))["groups"]) == 1

    result = await tool(http, pat, "rename_group", {"group": "bak", "name": "Boulangerie"})
    assert text_of(result) == 'Renamed "Bakery" to "Boulangerie".'
    await tool(http, pat, "add_items", {"items": [{"text": "Baguette"}, {"text": "Brioche"}], "group": "Boulangerie"})
    await tool(http, pat, "add_items", {"items": [{"text": "Milk"}]})

    result = await tool(http, pat, "delete_group", {"group": "boulangerie"})
    assert text_of(result) == 'Deleted the group "Boulangerie" and its 2 items.'
    listing = await api_list(http, admin)
    assert listing["groups"] == [] and [i["text"] for i in listing["items"]] == ["Milk"]
    assert 'No group matches "Nope"' in await tool_error(http, pat, "delete_group", {"group": "Nope"})


async def test_clear_completed(http, pat, admin):
    assert text_of(await tool(http, pat, "clear_completed")) == "There are no checked-off items to clear."
    await tool(http, pat, "add_items", {"items": [{"text": "Milk"}, {"text": "Eggs"}]})
    await tool(http, pat, "add_items", {"items": [{"text": "Flour"}], "group": "Baking"})
    await tool(http, pat, "check_items", {"items": ["milk", "flour"]})
    result = await tool(http, pat, "clear_completed")
    assert text_of(result) == "Cleared 2 checked-off items: Milk, Flour."
    listing = await api_list(http, admin)
    assert [i["text"] for i in listing["items"]] == ["Eggs"]
    assert [g["name"] for g in listing["groups"]] == ["Baking"]  # groups stay


# ---------------------------------------------------------------------------- recipes


async def test_add_recipe_from_text_skips_staples_by_default(http, pat, admin):
    ingredients = "Ingredients:\n2 cups all-purpose flour, sifted\nsalt\n3 eggs\nwater"
    result = await tool(http, pat, "add_recipe", {"name": "Pancakes", "ingredients": ingredients})
    text = text_of(result)
    assert text.startswith('Added "Pancakes" with 2 items:')
    assert "- [ ] All-purpose flour — 2 cups, sifted" in text
    assert "Skipped pantry staples: Salt, Water." in text
    listing = await api_list(http, admin)
    assert listing["groups"][0]["name"] == "Pancakes" and listing["groups"][0]["source"] == "recipe"
    assert len(listing["items"]) == 2

    result = await tool(
        http, pat, "add_recipe", {"name": "Pancakes", "ingredients": ingredients, "skip_staples": False}
    )
    assert result["structuredContent"]["skipped_staples"] == []
    assert len(result["structuredContent"]["items"]) == 4
    assert len((await api_list(http, admin))["groups"]) == 2  # each import is its own group


async def test_add_recipe_text_without_quantities_stays_a_recipe(http, pat, admin):
    # add_recipe always wraps its lines under an "Ingredients" heading: never a plain list, staples still skipped.
    result = await tool(http, pat, "add_recipe", {"name": "Toast", "ingredients": "Bread\nButter\nSalt"})
    assert [i["text"] for i in result["structuredContent"]["items"]] == ["Bread", "Butter"]
    listing = await api_list(http, admin)
    assert listing["groups"][0]["source"] == "recipe"


async def test_add_recipe_errors(http, pat):
    assert "ingredients" in await tool_error(http, pat, "add_recipe", {"name": "Nothing"})
    assert "ingredients" in await tool_error(
        http, pat, "add_recipe", {"name": "Nothing", "ingredients": "Ingredients:"}
    )
    # Nothing under the "Ingredients" heading but a link: never imported as a plain list.
    message = await tool_error(http, pat, "add_recipe", {"name": "X", "ingredients": "https://example.com/r"})
    assert "No ingredients found" in message
    message = await tool_error(http, pat, "add_recipe", {"name": "Seasoning", "ingredients": "salt\npepper"})
    assert "skip_staples=false" in message


async def test_add_recipe_from_url(app, http, pat, admin):
    page = (FIXTURES / "jsonld_graph.html").read_text()

    async def fetch(url: str) -> str:
        assert url == "https://example.com/pancakes"
        return page

    state = app.state
    state.recipe_service = RecipeService(state.list_service, state.household_service, state.settings, fetch)
    result = await tool(http, pat, "add_recipe", {"url": "https://example.com/pancakes"})
    assert text_of(result).startswith('Added "Fluffy Pancakes & Syrup" with 4 items:')
    group = (await api_list(http, admin))["groups"][0]
    assert group["source_url"] == "https://example.com/pancakes"

    state.recipe_service = RecipeService(state.list_service, state.household_service, state.settings, make_fetcher())
    message = await tool_error(http, pat, "add_recipe", {"url": "ftp://example.com/x"})
    assert "Only http and https links are supported." in message


# ---------------------------------------------------------------------------- caller context


async def test_tools_act_on_the_callers_household_only(http, mailer, pat, admin):
    await tool(http, pat, "add_items", {"items": [{"text": "Milk"}]})
    member = await member_via_invite(http, mailer, admin["token"], "member@example.com")
    member_pat = await create_pat(http, member["token"])
    assert "Milk" in text_of(await tool(http, member_pat, "get_list"))

    loner = await sign_in(http, mailer, "loner@example.com")
    loner_pat = await create_pat(http, loner["token"])
    message = await tool_error(http, loner_pat, "get_list")
    assert "household" in message
