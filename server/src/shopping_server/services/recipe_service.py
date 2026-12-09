"""Recipe parse/import, shared by HTTP routes and (later) MCP tools (plan step 3.3, decisions D9-D11)."""

import asyncio
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from shopping_server.auth.rate_limit import RateLimiter
from shopping_server.clock import utcnow
from shopping_server.config import Settings
from shopping_server.recipes import (
    DEFAULT_LIST_NAME,
    Fetcher,
    Ingredient,
    Kind,
    RecipeNotFound,
    extract_recipe,
    is_staple,
    parse_ingredients,
)
from shopping_server.recipes.llm import llm_cleanup, within_llm_limits
from shopping_server.schemas.ops import clean_source_url
from shopping_server.services.errors import ServiceError
from shopping_server.services.household_service import HouseholdService
from shopping_server.services.list_service import ListService

DEFAULT_GROUP_NAME = "Recipe"
# Group source per kind: a plain list is the user's own list, not a recipe.
GROUP_SOURCE: dict[Kind, str] = {"recipe": "recipe", "list": "manual"}
MAX_NAME = 200
MAX_TEXT = 500
MAX_NOTE = 2000


# Namespace for group ids derived from a raw import's op_id (fixed: retries must derive the same id).
_RAW_IMPORT_NAMESPACE = uuid.UUID("5d0f3c1e-7a52-4b8e-9c4f-2f6a1b7d9e30")


def raw_import_group_id(household_id: str, op_id: str) -> str:
    """Stable group id for a raw import sent with an ``op_id`` but no ``group_id``."""
    return str(uuid.uuid5(_RAW_IMPORT_NAMESPACE, f"{household_id}:{op_id}"))


def default_group_name(kind: Kind) -> str:
    return DEFAULT_LIST_NAME if kind == "list" else DEFAULT_GROUP_NAME


class RecipeImportError(ServiceError):
    status_code = 422


@dataclass(frozen=True)
class PreviewIngredient:
    name: str
    note: str | None
    raw: str
    is_staple: bool
    include: bool


@dataclass(frozen=True)
class RecipePreview:
    name: str
    source_url: str | None
    ingredients: list[PreviewIngredient]
    kind: Kind = "recipe"


@dataclass(frozen=True)
class ImportIngredient:
    name: str
    note: str | None = None


class RecipeService:
    def __init__(
        self,
        list_service: ListService,
        household_service: HouseholdService,
        settings: Settings,
        fetcher: Fetcher | None = None,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self._list = list_service
        self._households = household_service
        self._settings = settings
        self._fetcher = fetcher
        # Claude API calls per household per (sliding) day; over it, parsing falls back to the rule-based parser.
        self._llm_quota = RateLimiter(settings.llm_calls_per_household_per_day, timedelta(days=1), clock)

    def purge(self) -> None:
        """Drops idle LLM quota keys (periodic maintenance)."""
        self._llm_quota.purge()

    async def parse(
        self,
        household_id: str,
        *,
        text: str | None = None,
        url: str | None = None,
        files: list[tuple[str, bytes]] | None = None,
    ) -> RecipePreview:
        """Raises ``RecipeNotFound`` when nothing usable can be extracted.

        A plain list (``kind == "list"``) keeps every line as is: no quantity parsing, LLM cleanup or staples.
        """
        draft = await extract_recipe(text=text, url=url, files=files or [], fetch=self._fetcher)
        if draft.kind == "list":
            items = [PreviewIngredient(line, None, line, False, True) for line in draft.ingredient_lines]
            return RecipePreview(draft.name, clean_source_url(draft.source_url), items, kind="list")
        view = await self._households.get_household(household_id)
        ingredients: list[Ingredient] | None = None
        api_key = self._settings.anthropic_api_key
        if (
            view.household.llm_cleanup
            and api_key
            and within_llm_limits(draft.ingredient_lines)
            and self._llm_quota.try_hit(household_id)
        ):
            ingredients = await llm_cleanup(draft.ingredient_lines, api_key=api_key)
        if ingredients is None:
            ingredients = await asyncio.to_thread(parse_ingredients, draft.ingredient_lines)
        if not ingredients:
            raise RecipeNotFound("No ingredients found in the recipe.")
        preview = await asyncio.to_thread(_with_staples, ingredients, view.staples)
        return RecipePreview(draft.name, clean_source_url(draft.source_url), preview)

    async def import_(
        self,
        household_id: str,
        user_id: str,
        *,
        op_id: str,
        group_id: str,
        name: str,
        source_url: str | None,
        ingredients: Sequence[ImportIngredient],
        kind: Kind = "recipe",
    ) -> tuple[str, int, int]:
        """One ``group.create`` + N ``item.create`` ops in a single ``apply_ops`` call.

        Op ids derive from ``op_id`` so a retried import is entirely duplicate and reports the same result.
        """
        base = uuid.uuid5(uuid.NAMESPACE_OID, op_id)
        ops: list[dict[str, Any]] = [
            {
                "op_id": str(uuid.uuid5(base, "group")),
                "type": "group.create",
                "payload": {
                    "id": group_id,
                    "name": name.strip()[:MAX_NAME] or default_group_name(kind),
                    "source": GROUP_SOURCE[kind],
                    "source_url": clean_source_url(source_url),
                },
            }
        ]
        for ing in ingredients:
            text = ing.name.strip()[:MAX_TEXT]
            if not text:
                continue
            note = (ing.note or "").strip()[:MAX_NOTE] or None
            ops.append(
                {
                    "op_id": str(uuid.uuid5(base, f"item-{len(ops) - 1}")),
                    "type": "item.create",
                    # Deterministic so retries (and the duplicate check) line up.
                    "payload": {
                        "id": str(uuid.uuid5(base, f"item-id-{len(ops) - 1}")),
                        "text": text,
                        "note": note,
                        "group_id": group_id,
                    },
                }
            )
        if len(ops) == 1:
            raise RecipeImportError("No items to import.")
        seq, results = await self._list.apply_ops(household_id, user_id, ops)
        errors = [r.error for r in results if r.status == "error"]
        if errors:
            raise RecipeImportError(f"Import failed: {errors[0]}")
        item_count = sum(1 for r in results[1:] if r.status in ("applied", "duplicate"))
        return group_id, item_count, seq

    async def import_raw(
        self,
        household_id: str,
        user_id: str,
        *,
        text: str | None = None,
        url: str | None = None,
        files: list[tuple[str, bytes]] | None = None,
        op_id: str | None = None,
        group_id: str | None = None,
    ) -> tuple[str, int, int]:
        """Parse, then import everything that is not a pantry staple (raw posts, Share Extension outbox, Shortcuts).

        A plain list is imported whole: its lines are never staples. Idempotent per ``op_id``: without a ``group_id``
        one is derived from it, and once that group exists a retry returns it as it is now, without parsing (or
        fetching) again, since a second parse may come out differently. A ``group_id`` needs an ``op_id``.
        """
        if group_id and not op_id:
            raise RecipeImportError("group_id requires op_id.")
        if op_id:
            group_id = group_id or raw_import_group_id(household_id, op_id)
            existing = await self._list.group_item_count(household_id, group_id)
            if existing is not None:
                return group_id, existing, await self._list.get_seq(household_id)
        preview = await self.parse(household_id, text=text, url=url, files=files)
        chosen = [ImportIngredient(i.name, i.note) for i in preview.ingredients if i.include]
        if not chosen:
            raise RecipeNotFound("Every ingredient was a pantry staple; nothing to import.")
        return await self.import_(
            household_id,
            user_id,
            op_id=op_id or str(uuid.uuid4()),
            group_id=group_id or str(uuid.uuid4()),
            name=preview.name,
            source_url=preview.source_url,
            ingredients=chosen,
            kind=preview.kind,
        )


def _with_staples(ingredients: list[Ingredient], staples: list[str]) -> list[PreviewIngredient]:
    preview = []
    for ing in ingredients:
        staple = is_staple(ing.name, staples)
        preview.append(PreviewIngredient(ing.name, ing.note, ing.raw, staple, not staple))
    return preview
