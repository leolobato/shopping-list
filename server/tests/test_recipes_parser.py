import pytest

from shopping_server.recipes import Ingredient, is_staple, parse_ingredients, parse_line

# (raw, name, note). Rules documented in shopping_server/recipes/parser.py:
# - "Juice of 1 lemon" -> name "Lemon", note "juice of 1"
# - size words (large/medium/small) stay in the note; parentheticals next to the unit stay with the quantity
# - parentheticals elsewhere and text after the first comma become prep, appended after the quantity
CASES = [
    ("2 cups all-purpose flour, sifted", "All-purpose flour", "2 cups, sifted"),
    ("1 (14 oz) can diced tomatoes", "Diced tomatoes", "1 (14 oz) can"),
    ("Salt and pepper to taste", "Salt and pepper", "to taste"),
    ("3 large eggs", "Eggs", "3 large"),
    ("½ tsp ground cumin", "Ground cumin", "½ tsp"),
    ("1-2 cloves garlic, minced", "Garlic", "1-2 cloves, minced"),
    ("1–2 cloves garlic", "Garlic", "1–2 cloves"),
    ("1 to 2 tbsp olive oil", "Olive oil", "1 to 2 tbsp"),
    ("Juice of 1 lemon", "Lemon", "juice of 1"),
    ("Zest of 2 limes", "Limes", "zest of 2"),
    ("1 1/2 cups milk", "Milk", "1 1/2 cups"),
    ("1½ cups sugar", "Sugar", "1½ cups"),
    ("1 ½ cups sugar", "Sugar", "1 ½ cups"),
    ("¾ cup butter, melted", "Butter", "¾ cup, melted"),
    ("⅓ cup honey", "Honey", "⅓ cup"),
    ("⅔ cup oats", "Oats", "⅔ cup"),
    ("⅛ tsp nutmeg", "Nutmeg", "⅛ tsp"),
    ("¼ c. brown sugar", "Brown sugar", "¼ c"),
    ("1.5 lbs. ground beef", "Ground beef", "1.5 lbs"),
    ("2 lb chicken thighs", "Chicken thighs", "2 lb"),
    ("200g flour", "Flour", "200 g"),
    ("500 ml whole milk", "Whole milk", "500 ml"),
    ("1 kg potatoes (peeled and cubed)", "Potatoes", "1 kg, peeled and cubed"),
    ("2 T soy sauce", "Soy sauce", "2 T"),
    ("1 t vanilla extract", "Vanilla extract", "1 t"),
    ("1 tomato", "Tomato", "1"),
    ("2 tablespoons olive oil", "Olive oil", "2 tablespoons"),
    ("3 oz. cream cheese, softened", "Cream cheese", "3 oz, softened"),
    ("1 medium onion, diced", "Onion", "1 medium, diced"),
    ("2 small carrots", "Carrots", "2 small"),
    ("1 cup (240 ml) heavy cream", "Heavy cream", "1 cup (240 ml)"),
    ("2 (8-ounce) cans tomato sauce", "Tomato sauce", "2 (8-ounce) cans"),
    ("1 package yeast", "Yeast", "1 package"),
    ("2 sticks butter", "Butter", "2 sticks"),
    ("4 slices bacon, chopped", "Bacon", "4 slices, chopped"),
    ("1 bunch cilantro", "Cilantro", "1 bunch"),
    ("1 handful of spinach", "Spinach", "1 handful"),
    ("3 sprigs fresh thyme", "Fresh thyme", "3 sprigs"),
    ("Pinch of salt", "Salt", "Pinch"),
    ("1 pinch cayenne", "Cayenne", "1 pinch"),
    ("1 onion (diced)", "Onion", "1, diced"),
    ("2-inch piece fresh ginger", "2-inch piece fresh ginger", None),
    ("Fresh basil, for garnish", "Fresh basil", "for garnish"),
    ("**2 cups** flour", "Flour", "2 cups"),
    ("- 2 cups flour", "Flour", "2 cups"),
    ("• 2 cups flour", "Flour", "2 cups"),
    ("▢ 1 tsp salt", "Salt", "1 tsp"),
    ("*1 tsp* _salt_", "Salt", "1 tsp"),
    ("1 cup chicken broth or water", "Chicken broth or water", "1 cup"),
    ("2 cloves garlic", "Garlic", "2 cloves"),
    ("Butter, to taste", "Butter", "to taste"),
    ("1 cup lukewarm water", "Lukewarm water", "1 cup"),
    ("Olive oil", "Olive oil", None),
]


@pytest.mark.parametrize(("raw", "name", "note"), CASES)
def test_parse_line(raw: str, name: str, note: str | None) -> None:
    ing = parse_line(raw)
    assert ing is not None
    assert (ing.name, ing.note) == (name, note)
    assert ing.raw == raw.strip()


def test_enough_cases() -> None:
    assert len(CASES) >= 30


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "Sauce:",
        "**For the sauce:**",
        "**For the dough**",
        "__Topping__",
        "MIX",
        "PANCAKES",
        "FOR THE SAUCE",
        "---",
        "- Dough:",
    ],
)
def test_headers_and_empty_return_none(raw: str) -> None:
    assert parse_line(raw) is None


def test_all_caps_with_quantity_is_ingredient() -> None:
    assert parse_line("2 CUPS FLOUR") == Ingredient("FLOUR", "2 CUPS", "2 CUPS FLOUR")


def test_parse_ingredients_skips_headers() -> None:
    result = parse_ingredients(["Sauce:", "1 cup milk", "", "DOUGH", "2 eggs"])
    assert [i.name for i in result] == ["Milk", "Eggs"]


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Salt", True),
        ("Kosher salt", True),
        ("Sea salt", True),
        ("Black pepper", True),
        ("Freshly ground black pepper", True),
        ("Pepper", True),
        ("Salt and pepper", True),
        ("Salt & pepper", True),
        ("Salt and pepper to taste", True),
        ("Salts", True),
        ("Water", True),
        ("Cold water", True),
        ("Ice water", True),
        ("Ice", True),
        ("Salt and butter", False),
        ("Pepper flakes", False),
        ("Bell pepper", False),
        ("Sugar", False),
        ("Coconut water", False),
        ("", False),
    ],
)
def test_is_staple(name: str, expected: bool) -> None:
    from shopping_server.recipes import DEFAULT_STAPLES

    assert is_staple(name, DEFAULT_STAPLES) is expected


def test_is_staple_custom_staples() -> None:
    assert is_staple("Olive oil", {"olive oil"})
    assert not is_staple("Salt", {"olive oil"})
