import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy import CursorResult, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from shopping_server.clock import utcnow
from shopping_server.events import EventsHub
from shopping_server.models import Group, Household, Item, OpLog
from shopping_server.schemas import ops as schemas
from shopping_server.schemas.ops import OP_ADAPTER, ListSnapshot, OpResult
from shopping_server.services import positions

Status = str  # "applied" | "noop"


class OpError(Exception):
    """Raised by an op handler before any write; reported as a per-op `error` result."""


@dataclass(frozen=True)
class _Ctx:
    session: AsyncSession
    household_id: str
    user_id: str
    now: datetime


class ListService:
    """Single write path for the shopping list (REST ops, recipe import, MCP)."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        events: EventsHub,
        clock: Callable[[], datetime] = utcnow,
        *,
        max_items: int = 5000,
        max_groups: int = 1000,
    ) -> None:
        self._session_factory = session_factory
        self._events = events
        self._clock = clock
        # Per-household caps (disk exhaustion through the API, PATs or MCP).
        self._max_items = max_items
        self._max_groups = max_groups
        # One process, one writer at a time: avoids SQLite read->write upgrade failures.
        self._write_lock = asyncio.Lock()
        self._handlers: dict[str, Callable[[_Ctx, Any], Awaitable[Status]]] = {
            "item.create": self._item_create,
            "item.update": self._item_update,
            "item.check": self._item_check,
            "item.move": self._item_move,
            "item.delete": self._item_delete,
            "group.create": self._group_create,
            "group.update": self._group_update,
            "group.delete": self._group_delete,
            "items.clear_completed": self._clear_completed,
        }

    # ------------------------------------------------------------------ reads

    async def get_list(self, household_id: str) -> ListSnapshot:
        async with self._session_factory() as session:
            seq = await session.scalar(select(Household.seq).where(Household.id == household_id))
            groups = (await session.scalars(select(Group).where(Group.household_id == household_id))).all()
            items = (await session.scalars(select(Item).where(Item.household_id == household_id))).all()
        return ListSnapshot.model_validate(
            {
                "seq": seq or 0,
                "groups": positions.sorted_siblings(groups),
                "items": positions.sorted_siblings(items),
            },
            from_attributes=True,
        )

    async def get_seq(self, household_id: str) -> int:
        async with self._session_factory() as session:
            return await session.scalar(select(Household.seq).where(Household.id == household_id)) or 0

    async def group_item_count(self, household_id: str, group_id: str) -> int | None:
        """Number of items in the household's group (checked or not); ``None`` when it has no such group."""
        async with self._session_factory() as session:
            exists = await session.scalar(
                select(Group.id).where(Group.id == group_id, Group.household_id == household_id)
            )
            if exists is None:
                return None
            count = await session.scalar(
                select(func.count())
                .select_from(Item)
                .where(Item.household_id == household_id, Item.group_id == group_id)
            )
        return count or 0

    # ------------------------------------------------------------------ writes

    async def apply_ops(
        self,
        household_id: str,
        user_id: str,
        ops: Sequence[Mapping[str, Any] | BaseModel],
    ) -> tuple[int, list[OpResult]]:
        results: list[OpResult] = []
        async with self._write_lock:
            async with self._session_factory() as session:
                async with session.begin():
                    ctx = _Ctx(session, household_id, user_id, self._clock())
                    seq = await session.scalar(select(Household.seq).where(Household.id == household_id))
                    if seq is None:
                        raise ValueError(f"Unknown household {household_id}")
                    new_seq = seq + 1
                    for raw in ops:
                        results.append(await self._apply_one(ctx, raw, new_seq))
                    changed = any(r.status == "applied" for r in results)
                    if changed:
                        await session.execute(update(Household).where(Household.id == household_id).values(seq=new_seq))
                    else:
                        new_seq = seq
        if changed:
            self._events.publish(household_id, new_seq)
        return new_seq, results

    async def _apply_one(
        self,
        ctx: _Ctx,
        raw: Mapping[str, Any] | BaseModel,
        new_seq: int,
    ) -> OpResult:
        raw_id = raw.get("op_id") if isinstance(raw, Mapping) else getattr(raw, "op_id", None)
        op_id = raw_id if isinstance(raw_id, str) else ""
        try:
            op = OP_ADAPTER.validate_python(raw)
        except ValidationError as exc:
            first = exc.errors()[0]
            loc = ".".join(str(p) for p in first["loc"])
            return OpResult(op_id=op_id, status="error", error=f"Invalid op: {loc}: {first['msg']}")

        existing = await ctx.session.get(OpLog, op.op_id)
        if existing is not None:
            if existing.household_id != ctx.household_id:
                return OpResult(op_id=op.op_id, status="error", error="op_id already in use")
            return OpResult(op_id=op.op_id, status="duplicate")

        try:
            status = await self._handlers[op.type](ctx, op.payload)
        except OpError as exc:
            return OpResult(op_id=op.op_id, status="error", error=str(exc))

        ctx.session.add(
            OpLog(
                op_id=op.op_id,
                household_id=ctx.household_id,
                user_id=ctx.user_id,
                seq=new_seq,
                type=op.type,
                payload_json=json.dumps(op.payload.model_dump(mode="json")),
                applied_at=ctx.now,
            )
        )
        await ctx.session.flush()
        return OpResult(op_id=op.op_id, status=status)  # type: ignore[arg-type]

    # ------------------------------------------------------------------ lookups

    async def _item(self, ctx: _Ctx, item_id: str) -> Item | None:
        item = await ctx.session.get(Item, item_id)
        if item is not None and item.household_id != ctx.household_id:
            raise OpError("Item belongs to another household")
        return item

    async def _group(self, ctx: _Ctx, group_id: str) -> Group | None:
        group = await ctx.session.get(Group, group_id)
        if group is not None and group.household_id != ctx.household_id:
            raise OpError("Group belongs to another household")
        return group

    async def _next_item_position(self, ctx: _Ctx, group_id: str | None) -> float:
        stmt = select(func.max(Item.position)).where(Item.household_id == ctx.household_id)
        stmt = stmt.where(Item.group_id.is_(None) if group_id is None else Item.group_id == group_id)
        return positions.append_position(await ctx.session.scalar(stmt))

    async def _next_group_position(self, ctx: _Ctx) -> float:
        stmt = select(func.max(Group.position)).where(Group.household_id == ctx.household_id)
        return positions.append_position(await ctx.session.scalar(stmt))

    async def _fix_item_positions(self, ctx: _Ctx, group_id: str | None, moved_id: str) -> None:
        stmt = select(Item).where(Item.household_id == ctx.household_id)
        stmt = stmt.where(Item.group_id.is_(None) if group_id is None else Item.group_id == group_id)
        siblings = (await ctx.session.scalars(stmt)).all()
        if positions.needs_renumber(siblings, moved_id):
            positions.renumber(siblings)

    async def _fix_group_positions(self, ctx: _Ctx, moved_id: str) -> None:
        stmt = select(Group).where(Group.household_id == ctx.household_id)
        siblings = (await ctx.session.scalars(stmt)).all()
        if positions.needs_renumber(siblings, moved_id):
            positions.renumber(siblings)

    # ------------------------------------------------------------------ item ops

    async def _item_create(self, ctx: _Ctx, p: schemas.ItemCreate) -> Status:
        if await self._item(ctx, p.id) is not None:
            return "noop"
        if p.group_id is not None and await self._group(ctx, p.group_id) is None:
            return "noop"  # target group was deleted meanwhile
        count = await ctx.session.scalar(
            select(func.count()).select_from(Item).where(Item.household_id == ctx.household_id)
        )
        if (count or 0) >= self._max_items:
            raise OpError(f"The list is full ({self._max_items} items). Clear completed items first.")
        explicit = p.position is not None
        position = p.position if p.position is not None else await self._next_item_position(ctx, p.group_id)
        ctx.session.add(
            Item(
                id=p.id,
                household_id=ctx.household_id,
                group_id=p.group_id,
                text=p.text,
                note=p.note,
                position=position,
                created_by=ctx.user_id,
                updated_at=ctx.now,
            )
        )
        await ctx.session.flush()
        if explicit:
            await self._fix_item_positions(ctx, p.group_id, p.id)
        return "applied"

    async def _item_update(self, ctx: _Ctx, p: schemas.ItemUpdate) -> Status:
        item = await self._item(ctx, p.id)
        if item is None:
            return "noop"
        if p.text is not None:
            item.text = p.text
        if "note" in p.model_fields_set:
            item.note = p.note
        item.updated_at = ctx.now
        return "applied"

    async def _item_check(self, ctx: _Ctx, p: schemas.ItemCheck) -> Status:
        item = await self._item(ctx, p.id)
        if item is None:
            return "noop"
        if p.checked:
            if item.checked_at is None:
                item.checked_at = ctx.now
        else:
            item.checked_at = None
        item.updated_at = ctx.now
        return "applied"

    async def _item_move(self, ctx: _Ctx, p: schemas.ItemMove) -> Status:
        item = await self._item(ctx, p.id)
        if item is None:
            return "noop"
        if p.group_id is not None and await self._group(ctx, p.group_id) is None:
            return "noop"
        item.group_id = p.group_id
        item.position = p.position
        item.updated_at = ctx.now
        await ctx.session.flush()
        await self._fix_item_positions(ctx, p.group_id, p.id)
        return "applied"

    async def _item_delete(self, ctx: _Ctx, p: schemas.ItemDelete) -> Status:
        item = await self._item(ctx, p.id)
        if item is None:
            return "noop"
        await ctx.session.delete(item)
        await ctx.session.flush()
        return "applied"

    # ------------------------------------------------------------------ group ops

    async def _group_create(self, ctx: _Ctx, p: schemas.GroupCreate) -> Status:
        if await self._group(ctx, p.id) is not None:
            return "noop"
        count = await ctx.session.scalar(
            select(func.count()).select_from(Group).where(Group.household_id == ctx.household_id)
        )
        if (count or 0) >= self._max_groups:
            raise OpError(f"Too many groups ({self._max_groups}). Delete some first.")
        explicit = p.position is not None
        position = p.position if p.position is not None else await self._next_group_position(ctx)
        ctx.session.add(
            Group(
                id=p.id,
                household_id=ctx.household_id,
                name=p.name,
                position=position,
                source=p.source,
                source_url=p.source_url,
                created_by=ctx.user_id,
                created_at=ctx.now,
                updated_at=ctx.now,
            )
        )
        await ctx.session.flush()
        if explicit:
            await self._fix_group_positions(ctx, p.id)
        return "applied"

    async def _group_update(self, ctx: _Ctx, p: schemas.GroupUpdate) -> Status:
        group = await self._group(ctx, p.id)
        if group is None:
            return "noop"
        if p.name is not None:
            group.name = p.name
        if p.position is not None:
            group.position = p.position
        group.updated_at = ctx.now
        await ctx.session.flush()
        if p.position is not None:
            await self._fix_group_positions(ctx, p.id)
        return "applied"

    async def _group_delete(self, ctx: _Ctx, p: schemas.GroupDelete) -> Status:
        group = await self._group(ctx, p.id)
        if group is None:
            return "noop"
        await ctx.session.execute(delete(Item).where(Item.household_id == ctx.household_id, Item.group_id == p.id))
        await ctx.session.delete(group)
        await ctx.session.flush()
        return "applied"

    async def _clear_completed(self, ctx: _Ctx, p: schemas.ClearCompleted) -> Status:
        if not p.ids:
            return "noop"
        result = await ctx.session.execute(
            delete(Item).where(
                Item.household_id == ctx.household_id,
                Item.id.in_(p.ids),
                Item.checked_at.is_not(None),
            )
        )
        assert isinstance(result, CursorResult)
        return "applied" if result.rowcount else "noop"
