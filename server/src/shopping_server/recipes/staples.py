"""Staple detection: items that are assumed to be in the pantry (default ``include=false``)."""

import re
from collections.abc import Iterable

DEFAULT_STAPLES: frozenset[str] = frozenset(
    {"salt", "pepper", "black pepper", "kosher salt", "sea salt", "water", "ice"}
)

_ADJECTIVES = frozenset(
    {
        "fresh", "freshly", "ground", "kosher", "coarse", "coarsely", "fine", "finely", "cold", "warm", "hot",
        "boiling", "table", "flaky", "cracked", "iced", "lukewarm",
    }
)  # fmt: skip
_SPLIT_RE = re.compile(r"\s+(?:and|&|or)\s+|\s*[,/&]\s*", re.IGNORECASE)


def _singular(word: str) -> str:
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def _normalize_part(part: str) -> str:
    words = [_singular(w) for w in re.findall(r"[a-z]+", part.lower()) if w not in _ADJECTIVES]
    return " ".join(words)


def _parts(name: str) -> list[str]:
    text = re.sub(r"\([^)]*\)", " ", name.lower())
    text = re.sub(r"\bto taste\b", " ", text)
    return [p for p in (_normalize_part(x) for x in _SPLIT_RE.split(text)) if p]


def is_staple(name: str, staples: Iterable[str] = DEFAULT_STAPLES) -> bool:
    normalized = {n for s in staples if (n := _normalize_part(s))}
    singles = {w for n in normalized for w in n.split()} & normalized
    parts = _parts(name)
    if not parts:
        return False
    for part in parts:
        if part in normalized:
            continue
        if all(w in singles for w in part.split()):  # "ice water" -> ice + water
            continue
        return False
    return True
