"""Recipe extraction from Paprika files, shared text and URLs (plan step 3.1, decision D9).

Everything here is CPU-bound on attacker-controlled input, so `extract_recipe` runs the parsing in a worker thread
(`asyncio.to_thread`) and the inputs are bounded first: text at most `MAX_TEXT_BYTES` (else `InputTooLarge`), lines cut
to `MAX_LINE_CHARS`, at most `MAX_LINES` ingredient/list lines per draft, and archives limited to `MAX_ZIP_ENTRIES`
stored/deflated entries sharing one `MAX_DECOMPRESSED_BYTES` budget (zip entries, nested gzip and every file of the
request together).
"""

import asyncio
import gzip
import html
import io
import json
import logging
import re
import zipfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any, Literal

import httpx

from .parser import strip_bullet, strip_markdown
from .safe_fetch import MAX_FETCH_BYTES, Resolver, safe_fetch  # noqa: F401

logger = logging.getLogger(__name__)

Fetcher = Callable[[str], Awaitable[str]]
Kind = Literal["recipe", "list"]

MAX_DECOMPRESSED_BYTES = 20 * 1024 * 1024
MAX_ZIP_ENTRIES = 50
MAX_TEXT_BYTES = 256 * 1024
MAX_LINE_CHARS = 1000
MAX_LINES = 200
DEFAULT_NAME = "Recipe"
DEFAULT_LIST_NAME = "Shared List"
# Shared plain-text files that may be read as a plain list (any other file is only tried as a recipe).
_LIST_FILE_EXTENSIONS = (".txt", ".text", ".md", ".markdown")


class RecipeNotFound(Exception):
    """No usable recipe could be extracted from the supplied inputs."""


class InputTooLarge(RecipeNotFound):
    """The text is over `MAX_TEXT_BYTES` (HTTP 413)."""


TEXT_TOO_LARGE = f"The text is too long (limit {MAX_TEXT_BYTES // 1024} KB). Share a shorter selection."
FETCH_FAILED = "Couldn't fetch that page."


def bounded_text(text: str) -> str:
    """`text` with every line cut to `MAX_LINE_CHARS`; raises `InputTooLarge` over `MAX_TEXT_BYTES` (UTF-8)."""
    if len(text) > MAX_TEXT_BYTES or len(text.encode("utf-8", errors="replace")) > MAX_TEXT_BYTES:
        raise InputTooLarge(TEXT_TOO_LARGE)
    return "\n".join(line[:MAX_LINE_CHARS] for line in text.splitlines())


def _bounded_lines(lines: list[str]) -> list[str]:
    return [line[:MAX_LINE_CHARS] for line in lines[:MAX_LINES]]


class DecompressionBudget:
    """Bytes that may still be decompressed for one request (shared by every archive entry and file)."""

    def __init__(self, limit: int = MAX_DECOMPRESSED_BYTES) -> None:
        self.remaining = limit

    def read(self, fileobj: Any) -> bytes:
        data = fileobj.read(self.remaining + 1)
        if len(data) > self.remaining:
            self.remaining = 0
            raise ValueError("decompressed payload too large")
        self.remaining -= len(data)
        return bytes(data)


@dataclass(frozen=True)
class RecipeDraft:
    """``kind == "list"``: ``ingredient_lines`` are finished item names (one per line, kept verbatim)."""

    name: str
    source_url: str | None = None
    ingredient_lines: list[str] = field(default_factory=list)
    kind: Kind = "recipe"


# --------------------------------------------------------------------------- Paprika files


def _recipe_from_json_bytes(data: bytes, budget: DecompressionBudget) -> RecipeDraft | None:
    if data[:2] == b"\x1f\x8b":
        data = budget.read(gzip.GzipFile(fileobj=io.BytesIO(data)))
    try:
        obj = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(obj, dict):
        return None
    ingredients = obj.get("ingredients")
    if not isinstance(ingredients, str):
        return None
    lines = _bounded_lines([ln.strip() for ln in ingredients.splitlines() if ln.strip()])
    if not lines:
        return None
    name = obj.get("name")
    source_url = next(
        (v.strip() for k in ("source_url", "source") if isinstance(v := obj.get(k), str) and _URL_RE.match(v.strip())),
        None,
    )
    return RecipeDraft(
        name=strip_markdown(name[:MAX_LINE_CHARS]).strip() if isinstance(name, str) and name.strip() else DEFAULT_NAME,
        source_url=source_url,
        ingredient_lines=lines,
    )


def extract_from_paprika(data: bytes, budget: DecompressionBudget | None = None) -> RecipeDraft | None:
    """``.paprikarecipe`` (gzip JSON) or ``.paprikarecipes`` (zip of gzip JSON); first recipe with ingredients wins.

    Zip archives: at most `MAX_ZIP_ENTRIES` entries, only stored or deflated ones are read, and everything decompressed
    counts against `budget` (a fresh `MAX_DECOMPRESSED_BYTES` one when not given). ``None`` when over any limit.
    """
    budget = budget or DecompressionBudget()
    try:
        if data[:2] == b"PK":
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                infos = zf.infolist()
                if len(infos) > MAX_ZIP_ENTRIES:
                    return None
                for info in infos:
                    if info.is_dir() or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                        continue
                    if info.file_size > budget.remaining:
                        return None
                    with zf.open(info) as entry:
                        draft = _recipe_from_json_bytes(budget.read(entry), budget)
                    if draft:
                        return draft
            return None
        return _recipe_from_json_bytes(data, budget)
    except (OSError, EOFError, ValueError, NotImplementedError, RuntimeError, zipfile.BadZipFile):
        return None


# --------------------------------------------------------------------------- plain text

_URL_RE = re.compile(r"https?://[^\s<>\"')\]]+", re.IGNORECASE)
_HEADING_PREFIX = r"^[\s#>*_]*"
_HEADING_SUFFIX = r"[\s:*_]*$"
_INGREDIENTS_HEADING_RE = re.compile(rf"{_HEADING_PREFIX}ingredients?{_HEADING_SUFFIX}", re.IGNORECASE)
_END_HEADING_RE = re.compile(
    rf"{_HEADING_PREFIX}(?:directions|instructions|method|preparation|notes|nutrition|steps){_HEADING_SUFFIX}",
    re.IGNORECASE,
)

# Plain lists (Notes, Reminders, markdown, pasted text). Invisible characters: Notes' checklist attachments (U+FFFC),
# zero-width spaces/joiners, BOM.
_INVISIBLE_RE = re.compile("[\ufffc\u200b\u200c\u200d\u2060\ufeff]")
_SPACE = r"[\s\u00a0]"
# Applied with `.match(s, pos)` (anchored at `pos`), so no `^`.
_LIST_MARKER_RE = re.compile(
    "(?:"
    rf"[-*+]{_SPACE}*\[[ xX✓✔]?\](?={_SPACE}|$)"  # "- [ ] ", "- [x] ", "* [X] "
    rf"|\[[ xX✓✔]?\](?={_SPACE}|$)"  # "[ ] ", "[x] "
    rf"|[-*+–—](?={_SPACE}|$)"  # ASCII bullets and dashes need a space ("-5" is not a bullet)
    r"|[•◦▪▫‣⁃∙·○●■□▢◻◼☐☑☒✓✔✗✘]"  # Unicode bullets and checkboxes, with or without a space
    rf"|\d{{1,3}}[.)](?={_SPACE}|$)"  # "1. " / "1) " (not "1.5 kg")
    rf"){_SPACE}*"
)
# Runs of spaces, tabs and no-break spaces inside an item collapse to one space (Swift `ListText` does the same).
_INNER_SPACES_RE = re.compile("[\t \u00a0]+")


def _first_url(text: str) -> str | None:
    m = _URL_RE.search(text)
    return m.group(0).rstrip(".,;") if m else None


def strip_list_marker(line: str) -> str:
    """``"- [ ] Milk"`` / ``"☐ Milk"`` / ``"2) Milk"`` -> ``"Milk"``, repeatedly (``"• ☐ Milk"``); drops invisibles.

    Linear in the line length: markers are matched at an advancing index, never by re-slicing the string.
    """
    s = _INVISIBLE_RE.sub("", line).strip()
    pos, end = 0, len(s)
    while True:
        m = _LIST_MARKER_RE.match(s, pos)
        if not m or m.end() == pos:
            return s[pos:].strip() if pos else s
        pos = m.end()
        while pos < end and s[pos].isspace():
            pos += 1


def _is_url_line(line: str) -> bool:
    return bool(_URL_RE.fullmatch(line.strip()))


def _non_url_line_count(text: str) -> int:
    """Lines with something besides a bare URL (list markers removed), the title line included."""
    return sum(1 for ln in text.splitlines() if (s := strip_list_marker(ln)) and not _is_url_line(s))


def is_recipe_text(text: str) -> bool:
    """Shared text is a recipe only with an "Ingredients" heading (Paprika's text shares always have one).

    Anything else is a plain list (``extract_list_from_text``).
    """
    return any(_INGREDIENTS_HEADING_RE.fullmatch(ln.rstrip()) for ln in text.splitlines())


def extract_list_from_text(text: str) -> RecipeDraft | None:
    """Every non-empty line becomes one item, verbatim apart from list markers and runs of spaces; ``None`` if there
    are no items.

    A first line ending in ``:`` or starting with ``#`` is the list's name. Lines that are only a URL stay items (as in
    the app's ``ListText``); the first URL in the text becomes the source.
    """
    lines = [s for ln in text.splitlines() if (s := _INVISIBLE_RE.sub("", ln).strip())]
    name = DEFAULT_LIST_NAME
    if lines:
        first = strip_markdown(lines[0])
        if first.startswith("#") or first.endswith(":"):
            name = first.strip(" #:\t") or DEFAULT_LIST_NAME
            lines = lines[1:]
    items = _bounded_lines([_INNER_SPACES_RE.sub(" ", s) for ln in lines if (s := strip_list_marker(ln))])
    if not items:
        return None
    return RecipeDraft(name=name, source_url=_first_url(text), ingredient_lines=items, kind="list")


def extract_from_text(text: str) -> RecipeDraft | None:
    """Recipe text with an "Ingredients" heading: the lines under it, up to the next section heading (Directions,
    Notes...). ``None`` without a heading or without ingredient lines.
    """
    lines = [ln.rstrip() for ln in text.splitlines()]
    start = next((i for i, ln in enumerate(lines) if _INGREDIENTS_HEADING_RE.fullmatch(ln)), None)
    if start is None:
        return None

    # The title is the first non-URL line before the heading. A selection that starts at the heading has no title.
    name = DEFAULT_NAME
    for ln in lines[:start]:
        if not ln.strip():
            continue
        candidate = strip_markdown(strip_bullet(ln))
        if _URL_RE.fullmatch(candidate):
            continue
        name = candidate.strip(" #:") or DEFAULT_NAME
        break

    ingredient_lines: list[str] = []
    for ln in lines[start + 1 :]:
        if _END_HEADING_RE.fullmatch(ln):
            break
        if ln.strip():
            ingredient_lines.append(strip_bullet(ln))
    ingredient_lines = _bounded_lines([ln for ln in ingredient_lines if ln and not _URL_RE.fullmatch(ln)])
    if not ingredient_lines:
        return None
    return RecipeDraft(name=name, source_url=_first_url(text), ingredient_lines=ingredient_lines)


# --------------------------------------------------------------------------- URL / JSON-LD


class _LdJsonParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.blocks: list[str] = []
        self._buf: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "script" and any(
            k == "type" and (v or "").split(";")[0].strip().lower() == "application/ld+json" for k, v in attrs
        ):
            self._buf = []

    def handle_data(self, data: str) -> None:
        if self._buf is not None:
            self._buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._buf is not None:
            self.blocks.append("".join(self._buf))
            self._buf = None


def _is_recipe(node: dict[str, Any]) -> bool:
    t = node.get("@type")
    return t == "Recipe" or (isinstance(t, list) and "Recipe" in t)


def _find_recipes(node: Any) -> list[dict[str, Any]]:
    if isinstance(node, list):
        return [r for item in node for r in _find_recipes(item)]
    if not isinstance(node, dict):
        return []
    found = [node] if _is_recipe(node) else []
    for key in ("@graph", "mainEntity", "mainEntityOfPage"):
        found.extend(_find_recipes(node.get(key)))
    return found


def _text(value: Any) -> str:
    return re.sub(r"\s+", " ", html.unescape(value)).strip() if isinstance(value, str) else ""


def extract_from_html(page: str, url: str | None = None) -> RecipeDraft | None:
    parser = _LdJsonParser()
    parser.feed(page)
    parser.close()
    for block in parser.blocks:
        try:
            data = json.loads(block.strip(), strict=False)
        except (ValueError, RecursionError):
            continue
        for recipe in _find_recipes(data):
            raw = recipe.get("recipeIngredient") or recipe.get("ingredients")
            if isinstance(raw, str):
                raw = raw.splitlines()
            lines = _bounded_lines(
                [t for item in (raw if isinstance(raw, list) else [])[:MAX_LINES] if (t := _text(item))]
            )
            if not lines:
                continue
            name = _text(recipe.get("name"))[:MAX_LINE_CHARS] or DEFAULT_NAME
            return RecipeDraft(name=name, source_url=url, ingredient_lines=lines)
    return None


def make_fetcher(transport: httpx.AsyncBaseTransport | None = None, resolver: Resolver | None = None) -> Fetcher:
    async def fetch(url: str) -> str:
        return await safe_fetch(url, transport=transport, resolver=resolver)

    return fetch


# --------------------------------------------------------------------------- orchestration


@dataclass(frozen=True)
class _FetchPlan:
    """`_extract_offline` found nothing locally and the URL `target` should be fetched."""

    target: str


async def extract_recipe(
    *,
    text: str | None,
    url: str | None,
    files: list[tuple[str, bytes]],
    fetch: Fetcher | None = None,
) -> RecipeDraft:
    """Pick the source: Paprika file > recipe text > URL > plain list.

    - Text is a recipe only with an "Ingredients" heading (``is_recipe_text``); when no ingredients come out of it, it
      is read as a list instead.
    - The URL (explicit, else the first one in the text) is fetched only when the text has at most one line besides
      bare URLs: a page title or "Check this out https://...". Its errors then stand.
    - Any other text is a plain list (``kind == "list"``), never replaced by a fetched recipe; its source is the first
      URL in the text, else the explicit one.

    Parsing runs in a worker thread so a large or pathological payload never blocks the event loop. Raises
    ``InputTooLarge`` for text over ``MAX_TEXT_BYTES``.
    """
    plan = await asyncio.to_thread(_extract_offline, text, url, files)
    if isinstance(plan, RecipeDraft):
        return plan
    return await _extract_from_url(plan.target, fetch)


def _extract_offline(text: str | None, url: str | None, files: list[tuple[str, bytes]]) -> RecipeDraft | _FetchPlan:
    budget = DecompressionBudget()
    for _filename, data in files:
        draft = extract_from_paprika(data, budget)
        if draft:
            return draft

    explicit_url = (url or "").strip() or None
    list_text: str | None = None
    if text and text.strip():
        text = bounded_text(text)
        draft = extract_from_text(text) if is_recipe_text(text) else None
        if draft:
            if draft.source_url is None and explicit_url:
                return RecipeDraft(draft.name, explicit_url, draft.ingredient_lines)
            return draft
        list_text = text

    for filename, data in files:  # a shared plain-text file
        try:
            file_text = data.decode("utf-8")
        except UnicodeDecodeError:
            continue
        file_text = bounded_text(file_text)
        draft = extract_from_text(file_text) if is_recipe_text(file_text) else None
        if draft:
            return draft
        if list_text is None and filename.lower().endswith(_LIST_FILE_EXTENSIONS) and file_text.strip():
            list_text = file_text

    target = explicit_url or (_first_url(list_text) if list_text else None)
    if target and (list_text is None or _non_url_line_count(list_text) <= 1):
        return _FetchPlan(target)
    list_draft = extract_list_from_text(list_text) if list_text else None
    if not list_draft:
        raise RecipeNotFound("Nothing to add: no Paprika file, text or URL was provided.")
    if list_draft.source_url is None and explicit_url:
        return RecipeDraft(list_draft.name, explicit_url, list_draft.ingredient_lines, "list")
    return list_draft


async def _extract_from_url(target: str, fetch: Fetcher | None) -> RecipeDraft:
    """Errors never echo internal details (resolved addresses, exception text) back to the client."""
    if not re.match(r"https?://", target, re.IGNORECASE):
        raise RecipeNotFound("Only http and https links are supported.")
    try:
        page = await (fetch or make_fetcher())(target)
    except (httpx.HTTPError, OSError, ValueError, TimeoutError) as exc:
        logger.info("Fetching a recipe page failed: %s", exc)
        raise RecipeNotFound(FETCH_FAILED) from exc
    draft = await asyncio.to_thread(extract_from_html, page, target)
    if not draft:
        raise RecipeNotFound("No recipe found on that page.")
    return draft
