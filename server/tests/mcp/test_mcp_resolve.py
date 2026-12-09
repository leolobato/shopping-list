from datetime import UTC, datetime

import pytest

from shopping_server.mcp_resolve import ResolveError, find_group, resolve_group, resolve_items
from shopping_server.mcp_server import render_list
from shopping_server.schemas.ops import GroupOut, ItemOut, ListSnapshot

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def item(id_: str, text: str, group_id: str | None = None, checked: bool = False, note: str | None = None) -> ItemOut:
    return ItemOut(
        id=id_,
        group_id=group_id,
        text=text,
        note=note,
        position=1.0,
        checked_at=NOW if checked else None,
        created_by="u",
        updated_at=NOW,
    )


def group(id_: str, name: str, source: str = "manual") -> GroupOut:
    return GroupOut(id=id_, name=name, position=1.0, source=source, source_url=None, created_at=NOW)


SNAPSHOT = ListSnapshot(
    seq=3,
    groups=[group("g1", "Pasta night", "recipe"), group("g2", "Pasta salad"), group("g3", "Bakery")],
    items=[
        item("i1", "Milk"),
        item("i2", "Oat milk"),
        item("i3", "Milk", group_id="g1", checked=True),
        item("i4", "Spaghetti", group_id="g1", note="500 g"),
        item("i5", "Tomatoes"),
    ],
)


def texts(items: list[ItemOut]) -> list[str]:
    return [i.id for i in items]


def test_id_wins_over_names():
    assert texts(resolve_items(SNAPSHOT, ["i2"])) == ["i2"]


def test_exact_name_is_case_and_space_insensitive_and_beats_contains():
    with pytest.raises(ResolveError) as exc:
        resolve_items(SNAPSHOT, ["  MILK "])
    # Two exact "Milk" items: ambiguous, "Oat milk" is not a candidate at the exact tier.
    assert "matches 2 items" in str(exc.value) and "Oat milk" not in str(exc.value)
    assert "id i1" in str(exc.value) and "id i3" in str(exc.value)
    assert "(in Pasta night, checked, id i3)" in str(exc.value)


def test_prefer_breaks_ties():
    assert texts(resolve_items(SNAPSHOT, ["milk"], prefer=lambda i: i.checked_at is None)) == ["i1"]
    assert texts(resolve_items(SNAPSHOT, ["milk"], prefer=lambda i: i.checked_at is not None)) == ["i3"]


def test_prefix_then_contains():
    assert texts(resolve_items(SNAPSHOT, ["spag"])) == ["i4"]
    assert texts(resolve_items(SNAPSHOT, ["ghett"])) == ["i4"]
    assert texts(resolve_items(SNAPSHOT, ["oat"])) == ["i2"]


def test_not_found_and_errors_are_collected():
    with pytest.raises(ResolveError) as exc:
        resolve_items(SNAPSHOT, ["cheese", "milk", "tomatoes"])
    message = str(exc.value)
    assert 'No item matches "cheese".' in message and '"milk" matches 2 items' in message


def test_duplicates_are_dropped():
    assert texts(resolve_items(SNAPSHOT, ["tomatoes", "i5", "Tomato"])) == ["i5"]


def test_groups_fuzzy_and_exact():
    assert resolve_group(SNAPSHOT, "bak").id == "g3"
    with pytest.raises(ResolveError, match="matches 2 groups"):
        resolve_group(SNAPSHOT, "pasta")
    assert resolve_group(SNAPSHOT, "pasta n").id == "g1"
    assert find_group(SNAPSHOT, "bakery") is not None
    assert find_group(SNAPSHOT, "bak") is None  # exact only
    assert find_group(SNAPSHOT, "g2") is not None
    with pytest.raises(ResolveError):
        resolve_group(SNAPSHOT, "")


def test_render_list_format():
    rendered = render_list(SNAPSHOT, include_completed=True)
    assert rendered == (
        "Root:\n- [ ] Milk\n- [ ] Oat milk\n- [ ] Tomatoes\n"
        "Pasta night (recipe):\n- [ ] Spaghetti — 500 g\n- [x] Milk\n"
        "Pasta salad:\n(no items)\n"
        "Bakery:\n(no items)"
    )
    assert "(1 completed item hidden)" in render_list(SNAPSHOT, include_completed=False)
