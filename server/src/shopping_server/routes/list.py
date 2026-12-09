import json
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, HTTPException, Request
from sse_starlette import EventSourceResponse, ServerSentEvent

from shopping_server.auth.deps import HouseholdUser, require_household_or_pat
from shopping_server.events import EventsHub
from shopping_server.schemas.ops import ListSnapshot, OpsRequest, OpsResponse
from shopping_server.services.list_service import ListService

router = APIRouter(prefix="/api")


def get_list_service(request: Request) -> ListService:
    return request.app.state.list_service


def get_events(request: Request) -> EventsHub:
    return request.app.state.events


@router.get("/list", response_model=ListSnapshot)
async def get_list(
    user: HouseholdUser = Depends(require_household_or_pat),
    service: ListService = Depends(get_list_service),
) -> ListSnapshot:
    return await service.get_list(user.household_id)


@router.post("/ops", response_model=OpsResponse)
async def post_ops(
    body: OpsRequest,
    user: HouseholdUser = Depends(require_household_or_pat),
    service: ListService = Depends(get_list_service),
) -> OpsResponse:
    seq, results = await service.apply_ops(user.household_id, user.user_id, body.ops)
    return OpsResponse(seq=seq, results=results)


@router.get("/events")
async def get_events_stream(
    request: Request,
    user: HouseholdUser = Depends(require_household_or_pat),
    service: ListService = Depends(get_list_service),
    events: EventsHub = Depends(get_events),
) -> EventSourceResponse:
    household_id = user.household_id
    if events.connections(user.user_id) >= request.app.state.settings.max_sse_per_user:
        raise HTTPException(429, "Too many open live-update connections. Close other devices or tabs and try again.")

    async def stream() -> AsyncIterator[ServerSentEvent]:
        # Subscribe before reading the seq so no write is missed in between.
        with events.subscribe(household_id, user_id=user.user_id) as queue:
            seq = await service.get_seq(household_id)
            yield ServerSentEvent(event="changed", data=json.dumps({"seq": seq}))
            while True:
                seq = await queue.get()
                yield ServerSentEvent(event="changed", data=json.dumps({"seq": seq}))

    return EventSourceResponse(
        stream(),
        ping=request.app.state.settings.sse_ping_seconds,
        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"},
    )
