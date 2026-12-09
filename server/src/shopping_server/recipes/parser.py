"""Rule-based ingredient line parser (plan step 3.1, decision D10).

Hand-written regex rather than ``ingredient-parser-nlp``: that package pulls in numpy, nltk, pint and
downloads NLTK data at runtime, which is too heavy for the python:3.12-slim image.

Rules (also exercised in tests/test_recipes_parser.py):
- ``note`` = "<qty> [(paren)] [size] [unit] [(paren)]" followed by ", <prep>" parts; ``None`` if empty.
- Prep = text after the first top-level comma, parenthetical remarks in the name, and a trailing "to taste".
- "Juice of 1 lemon" / "Zest of 2 limes" -> name "Lemon", note "juice of 1".
- Headers (line ending with ":", whole-line bold, ALL-CAPS without digits) and empty lines -> ``None``.
- Name is sentence-cased (first letter upper-cased, rest untouched).
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class Ingredient:
    name: str
    note: str | None
    raw: str


_FRAC = "½¼¾⅓⅔⅕⅖⅗⅘⅙⅚⅛⅜⅝⅞"
_NUM = rf"(?:\d+\s+\d+/\d+|\d+\s*[{_FRAC}]|[{_FRAC}]|\d+/\d+|\d+(?:[.,]\d+)?)"
_RANGE = rf"{_NUM}(?:\s*(?:-|–|—|to)\s*{_NUM})?"
_QTY_RE = re.compile(rf"(?P<qty>{_RANGE})(?=[\s(A-Za-z]|$)\s*")

_UNITS = (
    r"(?i:cups?|tbsps?|tablespoons?|tsps?|teaspoons?|grams?|gms?|kgs?|kilograms?|mls?|milliliters?|millilitres?"
    r"|liters?|litres?|fl\.?\s*oz|ounces?|oz|pounds?|lbs?|pinch(?:es)?|dash(?:es)?|cloves?|cans?|jars?|bottles?|boxes|box|bags?|heads?|packages?|pkgs?"
    r"|packets?|sticks?|slices?|bunch(?:es)?|handfuls?|sprigs?|pieces?|c|g|l)|T|t"
)
_SIZE = r"(?i:extra[- ]large|large|medium|small)"
_PAREN = r"\([^)]*\)"
_LOOSE_UNIT_RE = re.compile(
    r"(?i:(?P<unit>pinch(?:es)?|dash(?:es)?|handful|bunch(?:es)?|sprigs?))(?![A-Za-z])\.?\s*(?:of\s+)?"
)
_UNIT_RE = re.compile(rf"(?P<unit>{_UNITS})(?![A-Za-z])\.?\s*")
_SIZE_RE = re.compile(rf"(?P<size>{_SIZE})\s+")
_PAREN_RE = re.compile(rf"(?P<paren>{_PAREN})\s*")
_OF_RE = re.compile(r"of\s+", re.IGNORECASE)
_JUICE_RE = re.compile(r"(?P<kind>juice|zest)\s+of\s+", re.IGNORECASE)

_BULLET_RE = re.compile(r"^(?:[•▢▪◦·☐□]\s*|[-–—]\s+|\*\s+)+")
_WHOLE_BOLD_RE = re.compile(r"^(\*\*|__)(?P<inner>.+?)\1$")
_BOLD_RE = re.compile(r"\*\*|__")
_ITALIC_STAR_RE = re.compile(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])")
_ITALIC_UNDER_RE = re.compile(r"(?<![\w_])_(?!\s)(.+?)(?<!\s)_(?![\w_])")
_TO_TASTE_RE = re.compile(r"[\s,]*\bto taste$", re.IGNORECASE)


def strip_bullet(line: str) -> str:
    return _BULLET_RE.sub("", line.strip(), count=1).strip()


def strip_markdown(text: str) -> str:
    text = _BOLD_RE.sub("", text)
    text = _ITALIC_STAR_RE.sub(r"\1", text)
    text = _ITALIC_UNDER_RE.sub(r"\1", text)
    return text.strip()


def is_header(raw: str) -> bool:
    """True for empty lines and section headings (``Sauce:``, ``**For the dough**``, ``MIX``)."""
    s = strip_bullet(raw)
    if not s:
        return True
    bold = _WHOLE_BOLD_RE.match(s)
    if bold and not bold.group("inner").lstrip()[:1].isdigit():
        return True
    s = strip_markdown(s)
    if not re.search(r"[^\W\d_]", s):
        return True
    if s.endswith(":"):
        return True
    return s.isupper() and not re.search(r"\d", s)


def _split_top_level_comma(text: str) -> tuple[str, str]:
    depth = 0
    for i, ch in enumerate(text):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            return text[:i], text[i + 1 :]
    return text, ""


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip(" ,.;:-")


def _unit_text(unit: str) -> str:
    return re.sub(r"\s+", " ", unit.rstrip("."))


def parse_line(raw: str) -> Ingredient | None:
    if is_header(raw):
        return None
    s = strip_markdown(strip_bullet(raw))
    s = re.sub(r"\s+", " ", s)

    prefix = ""
    jm = _JUICE_RE.match(s)
    if jm:
        prefix = f"{jm.group('kind').lower()} of"
        s = s[jm.end() :]

    qty_parts: list[str] = []
    pos = 0
    m = _QTY_RE.match(s)
    if m:
        qty_parts.append(re.sub(r"\s+", " ", m.group("qty")))
        pos = m.end()
        for pattern, group in ((_PAREN_RE, "paren"), (_SIZE_RE, "size"), (_UNIT_RE, "unit")):
            pm = pattern.match(s, pos)
            if pm:
                text = pm.group(group)
                qty_parts.append(_unit_text(text) if group == "unit" else text.strip())
                pos = pm.end()
                if group == "unit":
                    # "1 cup (240 ml) milk" / "1 (14 oz) can": a parenthetical next to the unit stays with the quantity
                    pm2 = _PAREN_RE.match(s, pos)
                    if pm2:
                        qty_parts.append(pm2.group("paren"))
                        pos = pm2.end()
        om = _OF_RE.match(s, pos)
        if om and len(qty_parts) > 1:
            pos = om.end()
    else:
        lm = _LOOSE_UNIT_RE.match(s)
        if lm:
            qty_parts.append(_unit_text(lm.group("unit")))
            pos = lm.end()
    rest = s[pos:]

    name_part, prep_part = _split_top_level_comma(rest)
    preps: list[str] = [p[1:-1].strip() for p in re.findall(_PAREN, name_part)]
    name_part = re.sub(_PAREN, " ", name_part)
    if _TO_TASTE_RE.search(name_part):
        name_part = _TO_TASTE_RE.sub("", name_part)
        preps.append("to taste")
    prep_part = _clean(prep_part)
    if prep_part:
        preps.append(prep_part)
    name = _clean(re.sub(r"^of\s+", "", _clean(name_part), flags=re.IGNORECASE))
    if not name:
        return None

    note_parts: list[str] = []
    qty_text = " ".join([prefix, *qty_parts]).strip()
    if qty_text:
        note_parts.append(qty_text)
    note_parts.extend(p for p in preps if p)
    note = ", ".join(note_parts) or None
    return Ingredient(name=name[0].upper() + name[1:], note=note, raw=raw.strip())


def parse_ingredients(lines: Iterable[str]) -> list[Ingredient]:
    return [ing for line in lines if (ing := parse_line(line)) is not None]
