import gzip
import io
import json
import zipfile
from pathlib import Path

import httpx
import pytest

from shopping_server.recipes import RecipeNotFound, extract_recipe, make_fetcher
from shopping_server.recipes.sources import (
    MAX_FETCH_BYTES,
    extract_from_text,
    extract_list_from_text,
    is_recipe_text,
    strip_list_marker,
)

FIXTURES = Path(__file__).parent / "fixtures" / "recipes"

PAPRIKA = {
    "uid": "ABC",
    "name": "**Pancakes**",
    "ingredients": "**For the batter:**\n2 cups flour\n1 cup milk\n\nTOPPING\n1 tbsp butter\n",
    "directions": "Mix.",
    "source_url": "https://example.com/pancakes",
    "photo_data": "A" * 1000,
}


def paprikarecipe(d: dict) -> bytes:
    return gzip.compress(json.dumps(d).encode())


def paprikarecipes(*recipes: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for i, r in enumerate(recipes):
            zf.writestr(f"{r['name']}-{i}.paprikarecipe", paprikarecipe(r))
    return buf.getvalue()


def html_fetcher(page: str, status: int = 200):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["user-agent"] == "Mozilla/5.0 (compatible; ShoppingList/1.0)"
        return httpx.Response(status, text=page)

    return make_fetcher(httpx.MockTransport(handler))


async def test_paprikarecipe_file() -> None:
    draft = await extract_recipe(text=None, url=None, files=[("p.paprikarecipe", paprikarecipe(PAPRIKA))])
    assert draft.name == "Pancakes"
    assert draft.source_url == "https://example.com/pancakes"
    assert draft.ingredient_lines == ["**For the batter:**", "2 cups flour", "1 cup milk", "TOPPING", "1 tbsp butter"]


async def test_paprikarecipes_zip_first_entry() -> None:
    other = {**PAPRIKA, "name": "Waffles"}
    data = paprikarecipes(PAPRIKA, other)
    draft = await extract_recipe(text=None, url=None, files=[("all.paprikarecipes", data)])
    assert draft.name == "Pancakes"


async def test_paprika_file_beats_text_and_url() -> None:
    draft = await extract_recipe(
        text="Other\nIngredients\n1 egg",
        url="https://example.com/x",
        files=[("p", paprikarecipe(PAPRIKA))],
        fetch=_boom,
    )
    assert draft.name == "Pancakes"


async def _boom(url: str) -> str:
    raise AssertionError("must not fetch")


async def test_corrupt_file_falls_through_to_text() -> None:
    draft = await extract_recipe(
        text="Toast\nIngredients:\n2 slices bread", url=None, files=[("x.paprikarecipe", b"\x1f\x8bnot gzip")]
    )
    assert draft.name == "Toast"


def test_text_with_heading_sections() -> None:
    draft = extract_from_text((FIXTURES / "plain_sections.txt").read_text())
    assert draft is not None
    assert draft.name == "Grandma's Lasagna"
    assert draft.source_url == "https://example.com/lasagna"
    assert draft.ingredient_lines == [
        "**For the sauce:**",
        "1 (14 oz) can diced tomatoes",
        "½ tsp ground cumin",
        "2 cloves garlic, minced",
        "DOUGH",
        "2 1/2 cups flour",
        "Salt and pepper to taste",
    ]


def test_text_heading_variants() -> None:
    draft = extract_from_text("Soup\n## INGREDIENTS\n1 onion\n2 carrots\nMethod:\nChop.")
    assert draft is not None and draft.ingredient_lines == ["1 onion", "2 carrots"]
    draft = extract_from_text("Soup\n**Ingredients**\n1 onion\nNotes\nNice")
    assert draft is not None and draft.ingredient_lines == ["1 onion"]


def test_text_without_ingredients_heading_is_not_recipe_text() -> None:
    text = "Quick Salad\nA lovely salad.\n2 cups arugula\n- olive oil\n½ lemon\nToss it together.\nInstructions\n3 mins"
    assert extract_from_text(text) is None
    assert extract_from_text("4 chicken thighs\n2 lemons\n3 cloves garlic\n1 tsp salt") is None


async def test_selection_of_only_quantities_is_a_list() -> None:
    # Selecting just an ingredient list (e.g. in Safari) without its heading: every line is kept verbatim.
    draft = await extract_recipe(text="4 chicken thighs\n2 lemons\n3 cloves garlic\n1 tsp salt", url=None, files=[])
    assert draft.kind == "list" and draft.name == "Shared List"
    assert draft.ingredient_lines == ["4 chicken thighs", "2 lemons", "3 cloves garlic", "1 tsp salt"]


def test_text_selection_starting_at_the_heading_has_no_title() -> None:
    draft = extract_from_text("Ingredients\n\n4 chicken thighs\n2 lemons")
    assert draft is not None
    assert draft.name == "Recipe"
    assert draft.ingredient_lines == ["4 chicken thighs", "2 lemons"]


def test_text_title_before_heading_may_look_like_an_ingredient() -> None:
    draft = extract_from_text("5-Minute Pasta\nIngredients\n200 g spaghetti")
    assert draft is not None
    assert draft.name == "5-Minute Pasta"
    assert draft.ingredient_lines == ["200 g spaghetti"]


def test_text_without_ingredients_is_none() -> None:
    assert extract_from_text("Just a note about dinner.\nSee you at 7.") is None
    assert extract_from_text("") is None
    assert extract_from_text("Soup\nIngredients\n\nMethod\nCook.") is None


async def test_recipe_text_without_ingredient_lines_falls_back_to_a_list() -> None:
    draft = await extract_recipe(text="Soup\nIngredients:\nhttps://example.com/soup", url=None, files=[], fetch=_boom)
    assert draft.kind == "list" and draft.name == "Shared List"
    assert draft.ingredient_lines == ["Soup", "Ingredients:", "https://example.com/soup"]


async def test_text_ingredients_use_explicit_url_as_source() -> None:
    draft = await extract_recipe(text="Soup\nIngredients\n1 onion", url="https://example.com/s", files=[])
    assert draft.source_url == "https://example.com/s"


async def test_url_only_text_fetches_page() -> None:
    page = (FIXTURES / "jsonld_graph.html").read_text()
    draft = await extract_recipe(
        text="Check this out https://example.com/pancakes", url=None, files=[], fetch=html_fetcher(page)
    )
    assert draft.name == "Fluffy Pancakes & Syrup"
    assert draft.source_url == "https://example.com/pancakes"
    assert draft.ingredient_lines == [
        "2 cups all-purpose flour",
        "1 1/2 cups milk",
        "2 large eggs",
        "1 tbsp sugar & honey",
    ]


async def test_url_param_with_custom_fetcher() -> None:
    seen: list[str] = []

    async def fetch(url: str) -> str:
        seen.append(url)
        return (
            '<script type="application/ld+json">[{"@type":"Recipe","name":"X","recipeIngredient":["1 egg"]}]</script>'
        )

    draft = await extract_recipe(text=None, url="https://e.com/r", files=[], fetch=fetch)
    assert seen == ["https://e.com/r"]
    assert draft.ingredient_lines == ["1 egg"]


async def test_url_without_recipe_raises() -> None:
    with pytest.raises(RecipeNotFound, match="No recipe found on that page"):
        await extract_recipe(text=None, url="https://e.com", files=[], fetch=html_fetcher("<html></html>"))


async def test_url_http_error_raises_not_found() -> None:
    with pytest.raises(RecipeNotFound, match="Couldn.t fetch that page"):
        await extract_recipe(text=None, url="https://e.com", files=[], fetch=html_fetcher("nope", status=404))


async def test_non_http_url_rejected() -> None:
    with pytest.raises(RecipeNotFound, match="Only http and https links are supported"):
        await extract_recipe(text=None, url="file:///etc/passwd", files=[], fetch=_boom)


async def test_nothing_usable_raises() -> None:
    with pytest.raises(RecipeNotFound, match="Nothing to add"):
        await extract_recipe(text="  ", url=None, files=[])


async def test_fetch_follows_redirects_and_caps_size() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/old":
            return httpx.Response(301, headers={"location": "https://example.com/new"})
        return httpx.Response(200, content=b"x" * (MAX_FETCH_BYTES + 5000))

    body = await make_fetcher(httpx.MockTransport(handler))("https://example.com/old")
    assert len(body) == MAX_FETCH_BYTES


# --------------------------------------------------------------------------- plain lists


async def test_plain_list_keeps_every_line_verbatim() -> None:
    text = "Milk\nEggs\n  whole wheat Bread \n\nSalt\n2 avocados, ripe\n"
    draft = await extract_recipe(text=text, url=None, files=[])
    assert draft.kind == "list"
    assert draft.name == "Shared List"
    assert draft.source_url is None
    assert draft.ingredient_lines == ["Milk", "Eggs", "whole wheat Bread", "Salt", "2 avocados, ripe"]


def test_notes_style_checklist_markers() -> None:
    text = (
        "☐ Milk\n☑ Eggs\n✓ Butter\n✔ Jam\n\ufffc\tBread\n•\tApples\n◦ Pears\n▪ Rice\n– Tea\n▢ Flour\n"
        "- [ ] Coffee\n- [x] Sugar\n* [X] Honey\n[ ] Oats\n[x] Yogurt\n- Cheese\n* Ham\n• ☐ Lemons\n"
        "\u200bSoap\n☐\n- \n•"
    )
    draft = extract_list_from_text(text)
    assert draft is not None and draft.kind == "list"
    assert draft.ingredient_lines == [
        "Milk", "Eggs", "Butter", "Jam", "Bread", "Apples", "Pears", "Rice", "Tea", "Flour",
        "Coffee", "Sugar", "Honey", "Oats", "Yogurt", "Cheese", "Ham", "Lemons", "Soap",
    ]  # fmt: skip


def test_numbered_list() -> None:
    draft = extract_list_from_text("1. Milk\n2) Eggs\n10. Bread\n3. 1.5 kg potatoes")
    assert draft is not None
    assert draft.ingredient_lines == ["Milk", "Eggs", "Bread", "1.5 kg potatoes"]
    assert not is_recipe_text("1. Milk\n2. Eggs\n3. Bread")


def test_strip_list_marker_keeps_quantities_and_dashes_inside() -> None:
    assert strip_list_marker("1.5 kg rice") == "1.5 kg rice"
    assert strip_list_marker("-5 degrees") == "-5 degrees"
    assert strip_list_marker("Half-and-half") == "Half-and-half"
    assert strip_list_marker("\u00a0-\u00a0Milk") == "Milk"


def test_markdown_heading_title() -> None:
    draft = extract_list_from_text("# Weekend BBQ\n- Sausages\n- Buns")
    assert draft is not None
    assert draft.name == "Weekend BBQ" and draft.ingredient_lines == ["Sausages", "Buns"]
    draft = extract_list_from_text("## **Party**\nChips")
    assert draft is not None and draft.name == "Party"


def test_colon_title() -> None:
    draft = extract_list_from_text("Groceries:\nMilk\nProduce:\nApples")
    assert draft is not None
    assert draft.name == "Groceries"
    assert draft.ingredient_lines == ["Milk", "Produce:", "Apples"]  # only the first line is a title


def test_list_keeps_url_lines_and_the_first_url_as_source() -> None:
    draft = extract_list_from_text("Milk\nhttps://example.com/list\nEggs")
    assert draft is not None
    assert draft.ingredient_lines == ["Milk", "https://example.com/list", "Eggs"]
    assert draft.source_url == "https://example.com/list"


def test_list_collapses_runs_of_spaces_tabs_and_no_break_spaces() -> None:
    draft = extract_list_from_text("Red \u00a0 onions\nGreen\t\tbeans\n\u00a0Leeks\u00a0")
    assert draft is not None
    assert draft.ingredient_lines == ["Red onions", "Green beans", "Leeks"]


def test_classification() -> None:
    assert is_recipe_text("Soup\nIngredients\nonion")
    assert is_recipe_text("Soup\n## **Ingredients:**\n- onion")
    # Only the "Ingredients" heading makes a recipe: not quantities, nor other recipe sections.
    assert not is_recipe_text("4 chicken thighs\n2 lemons\n3 cloves garlic\nolive oil")
    assert not is_recipe_text("- 2 cups flour\n- ½ tsp salt\n- butter")
    assert not is_recipe_text("Shopping:\nMilk\nDirections:\nBread")
    assert not is_recipe_text("Milk\nEggs\n2 avocados\nBread")


async def test_quantities_with_a_title_are_a_list() -> None:
    draft = await extract_recipe(text="# Groceries\n2 eggs\n1.5 kg flour\n3 apples\nSalt", url=None, files=[])
    assert draft.kind == "list" and draft.name == "Groceries"
    assert draft.ingredient_lines == ["2 eggs", "1.5 kg flour", "3 apples", "Salt"]


async def test_recipe_section_headings_without_ingredients_are_a_list() -> None:
    draft = await extract_recipe(text="Shopping:\nMilk\nDirections:\nBread", url=None, files=[])
    assert draft.kind == "list" and draft.name == "Shopping"
    assert draft.ingredient_lines == ["Milk", "Directions:", "Bread"]
    text = "Quick Salad\nA lovely salad.\n2 cups arugula\n- olive oil\nInstructions\n3 mins"
    draft = await extract_recipe(text=text, url=None, files=[])
    assert draft.kind == "list"
    assert draft.ingredient_lines == [
        "Quick Salad",
        "A lovely salad.",
        "2 cups arugula",
        "olive oil",
        "Instructions",
        "3 mins",
    ]


async def test_page_title_with_url_still_fetches() -> None:
    page = (FIXTURES / "jsonld_graph.html").read_text()
    draft = await extract_recipe(
        text="Fluffy Pancakes", url="https://example.com/pancakes", files=[], fetch=html_fetcher(page)
    )
    assert draft.kind == "recipe" and draft.name == "Fluffy Pancakes & Syrup"


async def test_page_title_and_url_in_the_text_fetches() -> None:
    page = (FIXTURES / "jsonld_graph.html").read_text()
    draft = await extract_recipe(
        text="Fluffy Pancakes\nhttps://example.com/pancakes", url=None, files=[], fetch=html_fetcher(page)
    )
    assert draft.kind == "recipe" and draft.name == "Fluffy Pancakes & Syrup"


async def test_list_with_url_is_never_fetched() -> None:
    draft = await extract_recipe(text="Milk\nEggs", url="https://example.com/notes", files=[], fetch=_boom)
    assert draft.kind == "list"
    assert draft.ingredient_lines == ["Milk", "Eggs"] and draft.source_url == "https://example.com/notes"
    draft = await extract_recipe(text="Shopping:\nMilk\nhttps://example.com/a", url=None, files=[], fetch=_boom)
    assert draft.kind == "list" and draft.name == "Shopping"
    assert draft.ingredient_lines == ["Milk", "https://example.com/a"] and draft.source_url == "https://example.com/a"
    # The first URL in the text is the source, over an explicit one.
    draft = await extract_recipe(text="Milk\nEggs https://a.com/x", url="https://b.com", files=[], fetch=_boom)
    assert draft.source_url == "https://a.com/x"


async def test_single_line_with_url_keeps_the_url_error() -> None:
    # A single line next to a URL is a page title, not a list: the URL's error stands.
    with pytest.raises(RecipeNotFound, match="No recipe found on that page"):
        await extract_recipe(text="Some page", url="https://e.com", files=[], fetch=html_fetcher("<html></html>"))
    with pytest.raises(RecipeNotFound, match="No recipe found on that page"):
        await extract_recipe(text="Some page\nhttps://e.com", url=None, files=[], fetch=html_fetcher("<html></html>"))


async def test_list_from_shared_text_file_only() -> None:
    draft = await extract_recipe(text=None, url=None, files=[("Groceries.txt", b"Milk\nEggs")])
    assert draft.kind == "list" and draft.ingredient_lines == ["Milk", "Eggs"]
    with pytest.raises(RecipeNotFound):
        await extract_recipe(text=None, url=None, files=[("data.json", b'{"a": 1}')])


async def test_quantity_list_keeps_first_line_as_item() -> None:
    draft = await extract_recipe(text="Milk\n2 eggs\n3 apples", url=None, files=[])
    assert draft.kind == "list" and draft.name == "Shared List"
    assert draft.ingredient_lines == ["Milk", "2 eggs", "3 apples"]


async def test_quantity_list_with_title_line() -> None:
    draft = await extract_recipe(text="Pancakes:\n2 eggs\n1 cup milk\nbutter", url=None, files=[])
    assert draft.kind == "list" and draft.name == "Pancakes"
    assert draft.ingredient_lines == ["2 eggs", "1 cup milk", "butter"]
