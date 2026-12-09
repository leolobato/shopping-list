import re
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, Field, StringConstraints, TypeAdapter, field_validator

Id = Annotated[str, StringConstraints(min_length=1, max_length=64)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Note = Annotated[str, StringConstraints(max_length=2000)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Position = Annotated[float, Field(allow_inf_nan=False)]
MAX_URL_LENGTH = 2000


def _http_url(value: str) -> str:
    if not re.match(r"https?://[^\s/?#]+", value, re.IGNORECASE) or any(ch.isspace() for ch in value):
        raise ValueError("must be an http(s) URL")
    return value


# A recipe's web page: http(s) only, at most 2000 characters.
SourceUrl = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=MAX_URL_LENGTH), AfterValidator(_http_url)
]


def clean_source_url(value: str | None) -> str | None:
    """`value` if it is a valid `SourceUrl`, else None (for URLs extracted from shared content)."""
    if not value:
        return None
    value = value.strip()
    try:
        return _http_url(value) if len(value) <= MAX_URL_LENGTH else None
    except ValueError:
        return None


class ItemCreate(BaseModel):
    id: Id
    text: Text
    note: Note | None = None
    group_id: Id | None = None
    position: Position | None = None


class ItemUpdate(BaseModel):
    """`note` explicitly set to null clears the note; omitting it leaves it unchanged."""

    id: Id
    text: Text | None = None
    note: Note | None = None


class ItemCheck(BaseModel):
    id: Id
    checked: bool


class ItemMove(BaseModel):
    id: Id
    group_id: Id | None
    position: Position


class ItemDelete(BaseModel):
    id: Id


class GroupCreate(BaseModel):
    id: Id
    name: Name
    position: Position | None = None
    source: Literal["manual", "recipe", "mcp"] = "manual"
    source_url: SourceUrl | None = None

    @field_validator("source_url", mode="before")
    @classmethod
    def _blank_url_is_none(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value


class GroupUpdate(BaseModel):
    id: Id
    name: Name | None = None
    position: Position | None = None


class GroupDelete(BaseModel):
    id: Id


class ClearCompleted(BaseModel):
    ids: list[Id] = Field(max_length=1000)


class ItemCreateOp(BaseModel):
    op_id: Id
    type: Literal["item.create"]
    payload: ItemCreate


class ItemUpdateOp(BaseModel):
    op_id: Id
    type: Literal["item.update"]
    payload: ItemUpdate


class ItemCheckOp(BaseModel):
    op_id: Id
    type: Literal["item.check"]
    payload: ItemCheck


class ItemMoveOp(BaseModel):
    op_id: Id
    type: Literal["item.move"]
    payload: ItemMove


class ItemDeleteOp(BaseModel):
    op_id: Id
    type: Literal["item.delete"]
    payload: ItemDelete


class GroupCreateOp(BaseModel):
    op_id: Id
    type: Literal["group.create"]
    payload: GroupCreate


class GroupUpdateOp(BaseModel):
    op_id: Id
    type: Literal["group.update"]
    payload: GroupUpdate


class GroupDeleteOp(BaseModel):
    op_id: Id
    type: Literal["group.delete"]
    payload: GroupDelete


class ClearCompletedOp(BaseModel):
    op_id: Id
    type: Literal["items.clear_completed"]
    payload: ClearCompleted


Op = Annotated[
    ItemCreateOp
    | ItemUpdateOp
    | ItemCheckOp
    | ItemMoveOp
    | ItemDeleteOp
    | GroupCreateOp
    | GroupUpdateOp
    | GroupDeleteOp
    | ClearCompletedOp,
    Field(discriminator="type"),
]

OP_ADAPTER: TypeAdapter[Op] = TypeAdapter(Op)


class OpsRequest(BaseModel):
    """Ops stay raw dicts here so one malformed op yields a per-op `error` instead of a 422 for the batch."""

    ops: list[dict[str, Any]] = Field(max_length=200)


class OpResult(BaseModel):
    op_id: str
    status: Literal["applied", "duplicate", "noop", "error"]
    error: str | None = None


class OpsResponse(BaseModel):
    seq: int
    results: list[OpResult]


class GroupOut(BaseModel):
    model_config = {"from_attributes": True}

    id: str
    name: str
    position: float
    source: str
    source_url: str | None
    created_at: datetime


class ItemOut(BaseModel):
    model_config = {"from_attributes": True}

    id: str
    group_id: str | None
    text: str
    note: str | None
    position: float
    checked_at: datetime | None
    created_by: str
    updated_at: datetime


class ListSnapshot(BaseModel):
    seq: int
    groups: list[GroupOut]
    items: list[ItemOut]
