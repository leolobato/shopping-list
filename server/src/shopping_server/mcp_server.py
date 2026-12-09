"""MCP server: shopping-list tools over Streamable HTTP at `/mcp` (plan step 4.2, decision D14).

Every tool resolves the caller's user and household from the bearer token (OAuth access token or personal access
token) and goes through `ListService` / `RecipeService` only, so MCP writes bump `seq` and reach phones over SSE.
Each write uses fresh op ids. Results carry a compact text rendering plus structured content.
"""

import re
import uuid
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from typing import Annotated, Any
from urllib.parse import urlsplit

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import CallToolResult, TextContent, ToolAnnotations
from pydantic import BaseModel, Field
from starlette.datastructures import State

from shopping_server.config import Settings
from shopping_server.mcp_resolve import ResolveError, find_group, resolve_group, resolve_items
from shopping_server.recipes import RecipeNotFound
from shopping_server.schemas.ops import GroupOut, ItemOut, ListSnapshot
from shopping_server.schemas.ops import Name as GroupName
from shopping_server.schemas.ops import Note as ItemNote
from shopping_server.schemas.ops import Text as ItemText
from shopping_server.services.errors import ServiceError
from shopping_server.services.list_service import ListService
from shopping_server.services.recipe_service import ImportIngredient, RecipeService

INSTRUCTIONS = (
    "Tools for the user's household shopping list (shared with their household in the Shopping List app). "
    "The list has ungrouped root items plus named groups (e.g. one per recipe). Items and groups can be referred to "
    "by name or by id; when a name is ambiguous the error lists the candidates with their ids. "
    "Checking an item off marks it bought; removing deletes it."
)

# Web clients that may call /mcp from a browser (DNS-rebinding protection rejects other Origins with 403).
KNOWN_WEB_ORIGINS = ["https://claude.ai", "https://chatgpt.com"]
LOCAL_HOSTS = ["localhost", "127.0.0.1", "[::1]", "testserver"]


class NewItem(BaseModel):
    # Same constraints as the `item.create` op, so bad input fails before any write (no partially applied batch).
    text: ItemText = Field(description="What to buy, e.g. 'Milk'.")
    note: ItemNote | None = Field(default=None, description="Optional detail, e.g. '2 litres' or 'ripe'.")


# ---------------------------------------------------------------------------- transport security


def transport_security(settings: Settings) -> TransportSecuritySettings:
    """Host/Origin allow-lists for /mcp: the public host, `ALLOWED_HOSTS`, and localhost (any port)."""
    public = urlsplit(settings.public_base_url)
    hosts: list[str] = []
    for host in [*settings.allowed_hosts, public.netloc, public.hostname or "", *LOCAL_HOSTS]:
        if host:
            hosts += [host, f"{host}:*"]
    origin = f"{public.scheme}://{public.netloc}"
    origins = [origin, *settings.allowed_origins, *KNOWN_WEB_ORIGINS]
    origins += [f"http://{h}:*" for h in LOCAL_HOSTS] + [f"http://{h}" for h in LOCAL_HOSTS]
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=list(dict.fromkeys(hosts)),
        allowed_origins=list(dict.fromkeys(origins)),
    )


# ---------------------------------------------------------------------------- rendering


def item_dict(item: ItemOut) -> dict[str, Any]:
    return {
        "id": item.id,
        "text": item.text,
        "note": item.note,
        "checked": item.checked_at is not None,
        "group_id": item.group_id,
    }


def item_line(item: ItemOut) -> str:
    box = "[x]" if item.checked_at else "[ ]"
    note = f" — {item.note}" if item.note else ""
    return f"- {box} {item.text}{note}"


def group_title(group: GroupOut) -> str:
    return f"{group.name} (recipe)" if group.source == "recipe" else group.name


def display_order(items: Sequence[ItemOut]) -> list[ItemOut]:
    """Unchecked items first, then checked ones, each in list order (as the app shows them, D6)."""
    return sorted(items, key=lambda i: i.checked_at is not None)


def list_order(snapshot: ListSnapshot, items: Sequence[ItemOut] | None = None) -> list[ItemOut]:
    """Items as they appear on screen: root section first, then each group, each in display order."""
    section: dict[str | None, int] = {g.id: n + 1 for n, g in enumerate(snapshot.groups)}
    return sorted(display_order(snapshot.items if items is None else items), key=lambda i: section.get(i.group_id, 0))


def render_list(snapshot: ListSnapshot, *, include_completed: bool) -> str:
    """Compact text like ``Root:\\n- [ ] Milk\\nPasta night (recipe):\\n- [x] Pasta — 500 g``."""
    by_group: dict[str | None, list[ItemOut]] = {}
    for item in display_order(snapshot.items):
        by_group.setdefault(item.group_id, []).append(item)

    def section(title: str, items: list[ItemOut], always: bool) -> list[str]:
        if not items and not always:
            return []
        shown = [i for i in items if include_completed or i.checked_at is None]
        hidden = len(items) - len(shown)
        lines = [f"{title}:", *(item_line(i) for i in shown)]
        if hidden:
            lines.append(f"({hidden} completed item{'s' if hidden != 1 else ''} hidden)")
        elif not items:
            lines.append("(no items)")
        return lines

    lines = section("Root", by_group.get(None, []), always=False)
    for group in snapshot.groups:
        lines += section(group_title(group), by_group.get(group.id, []), always=True)
    return "\n".join(lines) if lines else "The shopping list is empty."


def list_structure(snapshot: ListSnapshot, *, include_completed: bool) -> dict[str, Any]:
    def keep(item: ItemOut) -> bool:
        return include_completed or item.checked_at is None

    items = display_order(snapshot.items)
    return {
        "seq": snapshot.seq,
        "root": [item_dict(i) for i in items if i.group_id is None and keep(i)],
        "groups": [
            {
                "id": g.id,
                "name": g.name,
                "source": g.source,
                "items": [item_dict(i) for i in items if i.group_id == g.id and keep(i)],
            }
            for g in snapshot.groups
        ],
    }


def describe_items(items: Sequence[ItemOut | NewItem]) -> str:
    parts = []
    for item in items:
        note = f" ({item.note})" if item.note else ""
        parts.append(f"{item.text}{note}")
    return ", ".join(parts)


def result(text: str, structured: dict[str, Any]) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=text)], structured_content=structured)


def op(type_: str, **payload: Any) -> dict[str, Any]:
    return {"op_id": str(uuid.uuid4()), "type": type_, "payload": payload}


_INGREDIENTS_LINE = re.compile(r"^\W*ingredients?\W*$", re.IGNORECASE)


def recipe_text(name: str | None, ingredients: str) -> str:
    """Wraps free-form ingredient lines so the recipe parser keeps every line (not only ones starting with a qty)."""
    lines = [ln for ln in ingredients.splitlines() if not _INGREDIENTS_LINE.match(ln.strip())]
    return "\n".join([(name or "").strip() or "Recipe", "Ingredients", *lines])


# ---------------------------------------------------------------------------- server


def create_mcp_server(state: State, token_verifier: TokenVerifier, auth: AuthSettings) -> MCPServer:
    """`state` is the FastAPI `app.state`; services are read from it at call time (created by the lifespan)."""
    mcp = MCPServer("Shopping List", instructions=INSTRUCTIONS, token_verifier=token_verifier, auth=auth)

    def lists() -> ListService:
        service: ListService = state.list_service
        return service

    def recipes() -> RecipeService:
        service: RecipeService = state.recipe_service
        return service

    def caller() -> tuple[str, str]:
        token = get_access_token()
        if token is None or token.subject is None:
            raise ToolError("Not authenticated.")
        household_id = (token.claims or {}).get("household_id")
        if not household_id:
            raise ToolError(
                "Your account isn't part of a household yet. Create or join one in the Shopping List app first."
            )
        return str(household_id), token.subject

    @contextmanager
    def tool_errors() -> Iterator[None]:
        try:
            yield
        except (ResolveError, RecipeNotFound) as exc:
            raise ToolError(str(exc)) from exc
        except ServiceError as exc:
            raise ToolError(exc.detail) from exc

    async def apply(household_id: str, user_id: str, ops: list[dict[str, Any]]) -> int:
        seq, results = await lists().apply_ops(household_id, user_id, ops)
        errors = [r.error or "unknown error" for r in results if r.status == "error"]
        if errors:
            raise ToolError(f"The change was rejected: {'; '.join(errors)}")
        return seq

    def tool(
        name: str,
        title: str,
        description: str,
        *,
        read_only: bool = False,
        destructive: bool = False,
        idempotent: bool = False,
        open_world: bool = False,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        return mcp.tool(
            name=name,
            title=title,
            description=description,
            annotations=ToolAnnotations(
                title=title,
                read_only_hint=read_only,
                destructive_hint=None if read_only else destructive,
                idempotent_hint=None if read_only else idempotent,
                open_world_hint=open_world,
            ),
        )

    # ------------------------------------------------------------------ read

    @tool(
        "get_list",
        "Get shopping list",
        "Show the household shopping list: ungrouped (root) items first, then each group (for example a recipe) "
        "with its items. Checked-off items are hidden unless include_completed is true.",
        read_only=True,
    )
    async def get_list(
        include_completed: Annotated[bool, Field(description="Also show checked-off items.")] = False,
    ) -> CallToolResult:
        household_id, _user_id = caller()
        snapshot = await lists().get_list(household_id)
        return result(
            render_list(snapshot, include_completed=include_completed),
            list_structure(snapshot, include_completed=include_completed),
        )

    # ------------------------------------------------------------------ items

    @tool(
        "add_items",
        "Add items",
        "Add one or more items to the shopping list. Each item has a text (e.g. 'Milk') and an optional note "
        "(e.g. '2 litres'). Without a group the items go to the ungrouped root section. With a group (name or id), "
        "they are added to that group, which is created if no group has that exact name.",
    )
    async def add_items(
        items: Annotated[list[NewItem], Field(min_length=1, max_length=100, description="Items to add.")],
        group: Annotated[
            str | None, Field(description="Group name or id to add the items to; created if missing.")
        ] = None,
    ) -> CallToolResult:
        household_id, user_id = caller()
        with tool_errors():
            snapshot = await lists().get_list(household_id)
            ops: list[dict[str, Any]] = []
            target = find_group(snapshot, group) if group and group.strip() else None
            created = False
            group_id = target.id if target else None
            group_name = target.name if target else None
            if group and group.strip() and target is None:
                group_id, group_name, created = str(uuid.uuid4()), group.strip(), True
                ops.append(op("group.create", id=group_id, name=group_name, source="mcp"))
            new_ids = [str(uuid.uuid4()) for _ in items]
            for item_id, item in zip(new_ids, items, strict=True):
                ops.append(op("item.create", id=item_id, text=item.text, note=item.note or None, group_id=group_id))
            seq = await apply(household_id, user_id, ops)
        where = f'the new group "{group_name}"' if created else (f'"{group_name}"' if group_name else "the list")
        count = f"{len(items)} item{'s' if len(items) != 1 else ''}"
        return result(
            f"Added {count} to {where}: {describe_items(items)}.",
            {
                "seq": seq,
                "group": {"id": group_id, "name": group_name, "created": created} if group_id else None,
                "items": [
                    {"id": i, "text": it.text, "note": it.note, "checked": False, "group_id": group_id}
                    for i, it in zip(new_ids, items, strict=True)
                ],
            },
        )

    async def set_checked(refs: list[str], checked: bool) -> CallToolResult:
        household_id, user_id = caller()
        with tool_errors():
            snapshot = await lists().get_list(household_id)
            # When a name matches several items, prefer the one whose state would actually change.
            targets = resolve_items(snapshot, refs, prefer=lambda i: (i.checked_at is None) == checked)
            seq = await apply(household_id, user_id, [op("item.check", id=i.id, checked=checked) for i in targets])
        verb = "Checked off" if checked else "Unchecked"
        return result(
            f"{verb}: {describe_items(targets)}.",
            {"seq": seq, "items": [{**item_dict(i), "checked": checked} for i in targets]},
        )

    refs_field = Field(min_length=1, max_length=200, description="Item names or ids.")

    @tool(
        "check_items",
        "Check off items",
        "Mark items as bought (checked off). Items are given by name or id. Checked items stay on the list until "
        "cleared.",
        idempotent=True,
    )
    async def check_items(items: Annotated[list[str], refs_field]) -> CallToolResult:
        return await set_checked(items, True)

    @tool(
        "uncheck_items",
        "Uncheck items",
        "Mark checked-off items as not bought again. Items are given by name or id.",
        idempotent=True,
    )
    async def uncheck_items(items: Annotated[list[str], refs_field]) -> CallToolResult:
        return await set_checked(items, False)

    @tool(
        "update_item",
        "Update an item",
        "Change one item: its text, its note (an empty string removes the note) and/or its group. To move it, give "
        "group as an existing group name or id, or an empty string to move it to the ungrouped root section.",
    )
    async def update_item(
        item: Annotated[str, Field(description="Item name or id.")],
        text: Annotated[str | None, Field(description="New text.")] = None,
        note: Annotated[str | None, Field(description="New note; empty string removes it.")] = None,
        group: Annotated[str | None, Field(description="Group to move to; empty string for the root.")] = None,
    ) -> CallToolResult:
        household_id, user_id = caller()
        if text is None and note is None and group is None:
            raise ToolError("Nothing to change: give text, note and/or group.")
        with tool_errors():
            snapshot = await lists().get_list(household_id)
            (target,) = resolve_items(snapshot, [item])
            ops: list[dict[str, Any]] = []
            changes: list[str] = []
            update: dict[str, Any] = {}
            if text is not None and text.strip() and text.strip() != target.text:
                update["text"] = text.strip()
                changes.append(f'renamed to "{text.strip()}"')
            if note is not None and (note.strip() or None) != target.note:
                update["note"] = note.strip() or None
                changes.append(f'note set to "{note.strip()}"' if note.strip() else "note removed")
            if update:
                ops.append(op("item.update", id=target.id, **update))
            new_group: GroupOut | None = None
            if group is not None:
                new_group = resolve_group(snapshot, group) if group.strip() else None
                new_group_id = new_group.id if new_group else None
                if new_group_id != target.group_id:
                    siblings = [i.position for i in snapshot.items if i.group_id == new_group_id]
                    position = max(siblings, default=0.0) + 1.0
                    ops.append(op("item.move", id=target.id, group_id=new_group_id, position=position))
                    changes.append(f'moved to "{new_group.name}"' if new_group else "moved to the root")
            if not ops:
                return result(f'"{target.text}" already looks like that; nothing changed.', {"seq": snapshot.seq})
            seq = await apply(household_id, user_id, ops)
            updated = await lists().get_list(household_id)
        current = next((i for i in updated.items if i.id == target.id), target)
        return result(f'Updated "{target.text}": {", ".join(changes)}.', {"seq": seq, "item": item_dict(current)})

    @tool(
        "remove_items",
        "Remove items",
        "Permanently delete items from the list (to mark something as bought, use check_items instead). Items are "
        "given by name or id.",
        destructive=True,
    )
    async def remove_items(items: Annotated[list[str], refs_field]) -> CallToolResult:
        household_id, user_id = caller()
        with tool_errors():
            snapshot = await lists().get_list(household_id)
            targets = resolve_items(snapshot, items)
            seq = await apply(household_id, user_id, [op("item.delete", id=i.id) for i in targets])
        return result(f"Removed: {describe_items(targets)}.", {"seq": seq, "removed": [item_dict(i) for i in targets]})

    # ------------------------------------------------------------------ groups

    @tool(
        "create_group",
        "Create a group",
        "Create an empty group (a section of the list, e.g. 'Bakery' or a recipe name). Does nothing if a group "
        "with that name already exists.",
    )
    async def create_group(name: Annotated[GroupName, Field(description="Group name.")]) -> CallToolResult:
        household_id, user_id = caller()
        with tool_errors():
            snapshot = await lists().get_list(household_id)
            existing = find_group(snapshot, name)
            if existing is not None:
                return result(
                    f'A group named "{existing.name}" already exists.',
                    {"seq": snapshot.seq, "group": {"id": existing.id, "name": existing.name, "created": False}},
                )
            group_id = str(uuid.uuid4())
            seq = await apply(household_id, user_id, [op("group.create", id=group_id, name=name.strip(), source="mcp")])
        return result(
            f'Created the group "{name.strip()}".',
            {"seq": seq, "group": {"id": group_id, "name": name.strip(), "created": True}},
        )

    @tool(
        "rename_group",
        "Rename a group",
        "Rename a group, given by its current name or id.",
        idempotent=True,
    )
    async def rename_group(
        group: Annotated[str, Field(description="Current group name or id.")],
        name: Annotated[GroupName, Field(description="New name.")],
    ) -> CallToolResult:
        household_id, user_id = caller()
        with tool_errors():
            snapshot = await lists().get_list(household_id)
            target = resolve_group(snapshot, group)
            seq = await apply(household_id, user_id, [op("group.update", id=target.id, name=name.strip())])
        return result(
            f'Renamed "{target.name}" to "{name.strip()}".',
            {"seq": seq, "group": {"id": target.id, "name": name.strip()}},
        )

    @tool(
        "delete_group",
        "Delete a group",
        "Delete a group and every item in it, given by name or id.",
        destructive=True,
    )
    async def delete_group(group: Annotated[str, Field(description="Group name or id.")]) -> CallToolResult:
        household_id, user_id = caller()
        with tool_errors():
            snapshot = await lists().get_list(household_id)
            target = resolve_group(snapshot, group)
            count = sum(1 for i in snapshot.items if i.group_id == target.id)
            seq = await apply(household_id, user_id, [op("group.delete", id=target.id)])
        return result(
            f'Deleted the group "{target.name}" and its {count} item{"s" if count != 1 else ""}.',
            {"seq": seq, "group": {"id": target.id, "name": target.name}, "deleted_items": count},
        )

    @tool(
        "clear_completed",
        "Clear completed items",
        "Delete every checked-off item from the list. Groups are kept, even if they become empty.",
        destructive=True,
    )
    async def clear_completed() -> CallToolResult:
        household_id, user_id = caller()
        with tool_errors():
            snapshot = await lists().get_list(household_id)
            done = [i for i in list_order(snapshot) if i.checked_at is not None]
            if not done:
                return result("There are no checked-off items to clear.", {"seq": snapshot.seq, "removed": []})
            seq = await apply(household_id, user_id, [op("items.clear_completed", ids=[i.id for i in done])])
        return result(
            f"Cleared {len(done)} checked-off item{'s' if len(done) != 1 else ''}: {describe_items(done)}.",
            {"seq": seq, "removed": [item_dict(i) for i in done]},
        )

    # ------------------------------------------------------------------ recipes

    @tool(
        "add_recipe",
        "Add a recipe's ingredients",
        "Add a recipe's ingredients to the list as a new group named after the recipe. Give the ingredients as text, "
        "one per line (quantities welcome, e.g. '2 cups flour'), and/or the URL of a recipe web page to read them "
        "from. Ingredients are cleaned up into item + note (e.g. 'Flour' with note '2 cups'). Pantry staples on the "
        "household's staples list (salt, pepper, water, ...) are skipped unless skip_staples is false.",
        open_world=True,
    )
    async def add_recipe(
        name: Annotated[str | None, Field(max_length=200, description="Recipe name (becomes the group name).")] = None,
        ingredients: Annotated[str | None, Field(description="Ingredient lines, one per line.")] = None,
        url: Annotated[str | None, Field(description="Recipe web page (http/https).")] = None,
        skip_staples: Annotated[bool, Field(description="Skip the household's pantry staples.")] = True,
    ) -> CallToolResult:
        household_id, user_id = caller()
        # An "Ingredients" heading alone is no ingredients (the text would otherwise read as a plain list).
        has_text = any(
            ln.strip() and not _INGREDIENTS_LINE.match(ln.strip()) for ln in (ingredients or "").splitlines()
        )
        has_url = bool(url and url.strip())
        if not has_text and not has_url:
            raise ToolError("Give the ingredients as text and/or a recipe URL.")
        with tool_errors():
            preview = await recipes().parse(
                household_id,
                text=recipe_text(name, ingredients or "") if has_text else None,
                url=url.strip() if url and has_url else None,
            )
            if preview.kind == "list":  # the "Ingredients" heading had no ingredient lines under it
                raise ToolError("No ingredients found in the text.")
            chosen = [i for i in preview.ingredients if i.include or not skip_staples]
            skipped = [i for i in preview.ingredients if not (i.include or not skip_staples)]
            if not chosen:
                raise ToolError(
                    "Every ingredient is a pantry staple, so nothing was added. Call again with skip_staples=false "
                    "to add them anyway."
                )
            group_name = (name or "").strip() or preview.name
            group_id, count, seq = await recipes().import_(
                household_id,
                user_id,
                op_id=str(uuid.uuid4()),
                group_id=str(uuid.uuid4()),
                name=group_name,
                source_url=preview.source_url or (url.strip() if url and has_url else None),
                ingredients=[ImportIngredient(i.name, i.note) for i in chosen],
            )
        lines = [f'Added "{group_name}" with {count} item{"s" if count != 1 else ""}:']
        lines += [f"- [ ] {i.name}{f' — {i.note}' if i.note else ''}" for i in chosen]
        if skipped:
            lines.append(f"Skipped pantry staples: {', '.join(i.name for i in skipped)}.")
        return result(
            "\n".join(lines),
            {
                "seq": seq,
                "group": {"id": group_id, "name": group_name, "source_url": preview.source_url},
                "items": [{"text": i.name, "note": i.note} for i in chosen],
                "skipped_staples": [i.name for i in skipped],
            },
        )

    return mcp
