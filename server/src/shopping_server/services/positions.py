"""Ordering helpers (D6): REAL positions, append = max+1, midpoint insert, renumber when gap is tiny."""

from collections.abc import Sequence
from typing import Protocol

MIN_GAP = 1e-9


class Positioned(Protocol):
    id: str
    position: float


def append_position(current_max: float | None) -> float:
    return 1.0 if current_max is None else current_max + 1.0


def midpoint(before: float, after: float) -> float:
    return (before + after) / 2.0


def sorted_siblings[T: Positioned](rows: Sequence[T]) -> list[T]:
    return sorted(rows, key=lambda r: (r.position, r.id))


def needs_renumber(rows: Sequence[Positioned], moved_id: str) -> bool:
    """True if the moved row sits closer than MIN_GAP to a neighbour (or ties with one)."""
    ordered = sorted_siblings(rows)
    for index, row in enumerate(ordered):
        if row.id != moved_id:
            continue
        for neighbour in (
            ordered[index - 1] if index > 0 else None,
            ordered[index + 1] if index + 1 < len(ordered) else None,
        ):
            if neighbour is not None and abs(neighbour.position - row.position) < MIN_GAP:
                return True
    return False


def renumber(rows: Sequence[Positioned]) -> None:
    """Rewrite positions as 1.0, 2.0, ... preserving the current (position, id) order."""
    for index, row in enumerate(sorted_siblings(rows), start=1):
        row.position = float(index)
