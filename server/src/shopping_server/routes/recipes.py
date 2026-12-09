import asyncio
import base64
import binascii
from dataclasses import dataclass, field
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError, field_validator
from starlette.datastructures import UploadFile

from shopping_server.auth.deps import HouseholdUser, require_household_or_pat
from shopping_server.clock import utcnow
from shopping_server.recipes import InputTooLarge, RecipeNotFound
from shopping_server.recipes.archive import save_payload
from shopping_server.schemas.ops import SourceUrl
from shopping_server.services.recipe_service import ImportIngredient, RecipeService, default_group_name

router = APIRouter(prefix="/api/recipes")

MAX_PAYLOAD_BYTES = 15 * 1024 * 1024


class PreviewIngredientOut(BaseModel):
    name: str
    note: str | None
    raw: str
    is_staple: bool
    include: bool


class PreviewOut(BaseModel):
    name: str
    source_url: str | None
    ingredients: list[PreviewIngredientOut]
    # "list": plain lines (Notes, pasted text), kept verbatim; never staples. Additive (older clients ignore it).
    kind: Literal["recipe", "list"] = "recipe"


MAX_IMPORT_INGREDIENTS = 200


class ImportIngredientIn(BaseModel):
    name: str = Field(max_length=2000)
    note: str | None = Field(default=None, max_length=5000)


class ImportIn(BaseModel):
    op_id: str = Field(min_length=1, max_length=64)
    group_id: str = Field(min_length=1, max_length=64)
    name: str = Field(default="", max_length=1000)
    source_url: SourceUrl | None = None
    ingredients: list[ImportIngredientIn] = Field(max_length=MAX_IMPORT_INGREDIENTS)

    @field_validator("source_url", mode="before")
    @classmethod
    def _blank_url_is_none(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    # From the preview; a "list" group gets source "manual" and the default name "Shared List".
    kind: Literal["recipe", "list"] = "recipe"


class ImportOut(BaseModel):
    group_id: str
    item_count: int
    seq: int


@dataclass
class RawInputs:
    text: str | None = None
    url: str | None = None
    files: list[tuple[str, bytes]] = field(default_factory=list)
    json_body: dict[str, Any] | None = None
    fields: dict[str, str] = field(default_factory=dict)

    @property
    def total_bytes(self) -> int:
        return len((self.text or "").encode()) + len((self.url or "").encode()) + sum(len(d) for _, d in self.files)


def get_recipe_service(request: Request) -> RecipeService:
    return request.app.state.recipe_service


def _too_large() -> HTTPException:
    return HTTPException(413, "Payload too large (limit 15 MB)")


async def read_inputs(request: Request) -> RawInputs:
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_PAYLOAD_BYTES + 64 * 1024:
        raise _too_large()
    content_type = request.headers.get("content-type", "").lower()
    inputs = RawInputs()
    if content_type.startswith("multipart/form-data") or content_type.startswith("application/x-www-form-urlencoded"):
        form = await request.form()
        for key, value in form.multi_items():
            if isinstance(value, UploadFile):
                if key == "file":
                    inputs.files.append((value.filename or "file", await value.read()))
            elif key == "text":
                inputs.text = value
            elif key == "url":
                inputs.url = value
            else:
                inputs.fields[key] = value
    else:
        raw = await request.body()
        if len(raw) > MAX_PAYLOAD_BYTES:
            raise _too_large()
        try:
            body = await request.json()
        except ValueError as exc:
            raise HTTPException(422, "Request body must be JSON or multipart form data") from exc
        if not isinstance(body, dict):
            raise HTTPException(422, "Request body must be a JSON object")
        inputs.json_body = body
        text, url = body.get("text"), body.get("url")
        inputs.text = text if isinstance(text, str) else None
        inputs.url = url if isinstance(url, str) else None
        b64 = body.get("file_b64")
        if isinstance(b64, str) and b64:
            try:
                data = base64.b64decode(b64, validate=False)
            except (binascii.Error, ValueError) as exc:
                raise HTTPException(422, "file_b64 is not valid base64") from exc
            name = body.get("file_name")
            inputs.files.append((name if isinstance(name, str) and name else "file", data))
        for key in ("op_id", "group_id"):
            if isinstance(body.get(key), str):
                inputs.fields[key] = body[key]
    if inputs.total_bytes > MAX_PAYLOAD_BYTES:
        raise _too_large()
    return inputs


async def _archive(request: Request, user: HouseholdUser, inputs: RawInputs) -> None:
    settings = request.app.state.settings
    if not settings.import_archive:
        return
    await asyncio.to_thread(
        save_payload,
        settings.data_dir,
        household_id=user.household_id,
        now=utcnow(),
        text=inputs.text,
        url=inputs.url,
        files=inputs.files,
    )


@router.post("/parse", response_model=PreviewOut)
async def parse_recipe(
    request: Request,
    user: HouseholdUser = Depends(require_household_or_pat),
    service: RecipeService = Depends(get_recipe_service),
) -> PreviewOut:
    inputs = await read_inputs(request)
    await _archive(request, user, inputs)
    try:
        preview = await service.parse(user.household_id, text=inputs.text, url=inputs.url, files=inputs.files)
    except InputTooLarge as exc:
        raise HTTPException(413, str(exc)) from exc
    except RecipeNotFound as exc:
        raise HTTPException(422, str(exc)) from exc
    return PreviewOut.model_validate(preview, from_attributes=True)


@router.post("/import", response_model=ImportOut)
async def import_recipe(
    request: Request,
    user: HouseholdUser = Depends(require_household_or_pat),
    service: RecipeService = Depends(get_recipe_service),
) -> ImportOut:
    inputs = await read_inputs(request)
    await _archive(request, user, inputs)
    try:
        if inputs.json_body is not None and "ingredients" in inputs.json_body:
            try:
                body = ImportIn.model_validate(inputs.json_body)
            except ValidationError as exc:
                raise HTTPException(
                    422, exc.errors(include_url=False, include_context=False, include_input=False)
                ) from exc
            group_id, item_count, seq = await service.import_(
                user.household_id,
                user.user_id,
                op_id=body.op_id,
                group_id=body.group_id,
                name=body.name.strip() or default_group_name(body.kind),
                source_url=body.source_url,
                ingredients=[ImportIngredient(i.name, i.note) for i in body.ingredients],
                kind=body.kind,
            )
        else:
            group_id, item_count, seq = await service.import_raw(
                user.household_id,
                user.user_id,
                text=inputs.text,
                url=inputs.url,
                files=inputs.files,
                op_id=inputs.fields.get("op_id") or None,
                group_id=inputs.fields.get("group_id") or None,
            )
    except InputTooLarge as exc:
        raise HTTPException(413, str(exc)) from exc
    except RecipeNotFound as exc:
        raise HTTPException(422, str(exc)) from exc
    return ImportOut(group_id=group_id, item_count=item_count, seq=seq)
