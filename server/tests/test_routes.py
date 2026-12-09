import asyncio
import json

import httpx
import pytest

from shopping_server.auth.deps import CurrentUser, current_user


def op(op_id, type_, **payload):
    return {"op_id": op_id, "type": type_, "payload": payload}


async def test_healthz(client):
    r = await client.get("/healthz")
    assert r.json() == {"ok": True}


async def test_stub_current_user_rejects_by_default(env):
    transport = httpx.ASGITransport(app=env.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        assert (await c.get("/api/list")).status_code == 401


async def test_user_without_household_is_403(env):
    env.app.dependency_overrides[current_user] = lambda: CurrentUser("u1", None)
    transport = httpx.ASGITransport(app=env.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        assert (await c.get("/api/list")).status_code == 403
        assert (await c.post("/api/ops", json={"ops": []})).status_code == 403


async def test_empty_list(client):
    r = await client.get("/api/list")
    assert r.status_code == 200
    assert r.json() == {"seq": 0, "groups": [], "items": []}


async def test_ops_roundtrip_and_list_shape(client):
    r = await client.post(
        "/api/ops",
        json={
            "ops": [
                op("a", "group.create", id="g1", name="Produce"),
                op("b", "item.create", id="i1", text="Apples", group_id="g1"),
                op("c", "item.check", id="i1", checked=True),
                op("d", "item.delete", id="nope"),
                op("e", "bad.type"),
            ]
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["seq"] == 1
    assert [x["status"] for x in body["results"]] == ["applied", "applied", "applied", "noop", "error"]
    assert body["results"][4]["error"]
    snap = (await client.get("/api/list")).json()
    assert snap["seq"] == 1
    assert set(snap["groups"][0]) == {"id", "name", "position", "source", "source_url", "created_at"}
    item = snap["items"][0]
    assert set(item) == {"id", "group_id", "text", "note", "position", "checked_at", "created_by", "updated_at"}
    assert item["checked_at"] is not None and item["created_by"] == "u1"


async def test_ops_retry_is_duplicate(client):
    body = {"ops": [op("a", "item.create", id="i1", text="x")]}
    await client.post("/api/ops", json=body)
    r = await client.post("/api/ops", json=body)
    assert r.json()["results"][0]["status"] == "duplicate"
    assert r.json()["seq"] == 1


async def test_ops_malformed_body_is_422(client):
    assert (await client.post("/api/ops", json={"nope": 1})).status_code == 422


async def test_ops_cross_household_via_http(client, service, env):
    await service.apply_ops(env.hid2, env.uid2, [op("x", "item.create", id="theirs", text="t")])
    r = await client.post("/api/ops", json={"ops": [op("a", "item.delete", id="theirs")]})
    assert r.json()["results"][0]["status"] == "error"
    assert len((await service.get_list(env.hid2)).items) == 1


async def test_events_route_registered_with_streaming_response(env):
    """Run the endpoint function directly to avoid ASGITransport buffering the infinite stream."""
    from starlette.requests import Request

    from shopping_server.auth.deps import HouseholdUser
    from shopping_server.routes.list import get_events_stream

    scope = {"type": "http", "app": env.app, "headers": [], "method": "GET", "path": "/api/events"}
    response = await get_events_stream(
        Request(scope), HouseholdUser("u1", env.hid), env.app.state.list_service, env.app.state.events
    )
    assert response.headers["x-accel-buffering"] == "no"
    assert response.ping_interval == pytest.approx(0.2)
    iterator = response.body_iterator
    first = await asyncio.wait_for(anext(iterator), 2)
    assert first.event == "changed" and json.loads(first.data) == {"seq": 0}
    assert env.app.state.events.subscriber_count(env.hid) == 1

    await env.app.state.list_service.apply_ops(env.hid, env.uid, [op("a", "item.create", id="i", text="x")])
    second = await asyncio.wait_for(anext(iterator), 2)
    assert json.loads(second.data) == {"seq": 1}
    await iterator.aclose()
    assert env.app.state.events.subscriber_count(env.hid) == 0
