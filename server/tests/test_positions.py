from dataclasses import dataclass

from shopping_server.services import positions


@dataclass
class Row:
    id: str
    position: float


def test_append_position():
    assert positions.append_position(None) == 1.0
    assert positions.append_position(4.5) == 5.5


def test_midpoint():
    assert positions.midpoint(1.0, 2.0) == 1.5


def test_needs_renumber_and_renumber():
    rows = [Row("a", 1.0), Row("b", 1.0 + 1e-10), Row("c", 5.0)]
    assert positions.needs_renumber(rows, "b")
    assert not positions.needs_renumber(rows, "c")
    positions.renumber(rows)
    assert [(r.id, r.position) for r in rows] == [("a", 1.0), ("b", 2.0), ("c", 3.0)]


def test_tie_broken_by_id():
    rows = [Row("b", 1.0), Row("a", 1.0)]
    assert positions.needs_renumber(rows, "a")
    positions.renumber(rows)
    assert {r.id: r.position for r in rows} == {"a": 1.0, "b": 2.0}
