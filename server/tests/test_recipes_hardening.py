"""H3 (parsing DoS), M1 (SSRF pinning), M6 (import archive), M7 (LLM cost) and input caps on recipes/lists."""

import asyncio
import gzip
import io
import json
import os
import threading
import time
import zipfile
from pathlib import Path
from typing import Any

import httpcore
import httpx
import pytest

from shopping_server.recipes import Ingredient, sources
from shopping_server.recipes.archive import MAX_PAYLOAD_BYTES, save_payload
from shopping_server.recipes.llm import MAX_LLM_LINES, within_llm_limits
from shopping_server.recipes.safe_fetch import PinnedBackend, UnsafeURL, safe_fetch, vet_url
from shopping_server.recipes.sources import (
    MAX_LINE_CHARS,
    MAX_LINES,
    MAX_TEXT_BYTES,
    MAX_ZIP_ENTRIES,
    InputTooLarge,
    RecipeNotFound,
    extract_from_paprika,
    extract_recipe,
    strip_list_marker,
)
from shopping_server.services import recipe_service

RECIPE = {"name": "Pancakes", "ingredients": "2 cups flour\n1 cup milk\n"}


def gz_recipe(recipe: dict[str, Any] = RECIPE) -> bytes:
    return gzip.compress(json.dumps(recipe).encode())


def zip_of(entries: list[tuple[str, bytes]], compression: int = zipfile.ZIP_DEFLATED) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=compression) as zf:
        for name, data in entries:
            zf.writestr(name, data)
    return buf.getvalue()


# ---------------------------------------------------------------------------- H3: linear parsing, caps, threads


def test_strip_list_marker_is_linear_and_unchanged() -> None:
    for line, expected in [
        ("- [ ] Milk", "Milk"),
        ("• ☐ Milk", "Milk"),
        ("2) Milk", "Milk"),
        ("1.5 kg flour", "1.5 kg flour"),
        ("-5 degrees", "-5 degrees"),
        ("  * [x]   Eggs  ", "Eggs"),
        ("￼☐ Bread", "Bread"),
        ("- - - Butter", "Butter"),
        ("-", ""),
    ]:
        assert strip_list_marker(line) == expected, line
    started = time.perf_counter()
    assert strip_list_marker("- " * 320_000 + "Milk") == "Milk"
    assert strip_list_marker("•" * 320_000) == ""
    assert time.perf_counter() - started < 1.0  # was ~1.5 s for the first alone (quadratic re-slicing)


async def test_text_over_cap_is_rejected() -> None:
    with pytest.raises(InputTooLarge, match="too long"):
        await extract_recipe(text="x" * (MAX_TEXT_BYTES + 1), url=None, files=[])
    # Multi-byte characters count as bytes.
    with pytest.raises(InputTooLarge):
        await extract_recipe(text="é" * (MAX_TEXT_BYTES // 2 + 1), url=None, files=[])
    with pytest.raises(InputTooLarge):
        await extract_recipe(text=None, url=None, files=[("big.txt", b"a\n" * MAX_TEXT_BYTES)])


async def test_long_lines_are_truncated_and_line_count_capped() -> None:
    draft = await extract_recipe(text="Milk " + "x" * 5000 + "\nEggs", url=None, files=[])
    assert draft.kind == "list" and len(draft.ingredient_lines[0]) == MAX_LINE_CHARS
    draft = await extract_recipe(text="\n".join(f"item {i}" for i in range(1000)), url=None, files=[])
    assert len(draft.ingredient_lines) == MAX_LINES


async def test_pathological_text_parses_quickly() -> None:
    started = time.perf_counter()
    for text in ["- " * 120_000, "*a " * 80_000, ("1 " * 499 + "\n") * 250, ("*a *a " * 160 + "\n") * 250]:
        try:
            await extract_recipe(text=text[: MAX_TEXT_BYTES - 1], url=None, files=[])
        except RecipeNotFound:
            pass
    assert time.perf_counter() - started < 3.0


async def test_extraction_runs_in_a_worker_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[bool] = []
    original = sources._extract_offline

    def spy(*args: Any) -> Any:
        seen.append(threading.current_thread() is threading.main_thread())
        return original(*args)

    monkeypatch.setattr(sources, "_extract_offline", spy)
    await extract_recipe(text="Milk\nEggs", url=None, files=[])
    assert seen == [False]


def test_zip_entry_count_limit() -> None:
    entries = [(f"r{i}.paprikarecipe", b"not a recipe") for i in range(MAX_ZIP_ENTRIES)]
    entries.append(("last.paprikarecipe", gz_recipe()))
    assert extract_from_paprika(zip_of(entries)) is None
    assert extract_from_paprika(zip_of(entries[-MAX_ZIP_ENTRIES:])) is not None


def test_zip_only_stored_or_deflated_entries() -> None:
    assert extract_from_paprika(zip_of([("r.paprikarecipe", gz_recipe())], zipfile.ZIP_BZIP2)) is None
    assert extract_from_paprika(zip_of([("r.paprikarecipe", gz_recipe())], zipfile.ZIP_STORED)) is not None


def test_bomb_is_rejected_quickly() -> None:
    """bomb.py: 20 bzip2 entries of 20 MB of zeros took ~0.8 s each; now skipped without decompressing."""
    blob = b"\0" * (20 * 1024 * 1024)
    data = zip_of([(f"r{i}.json", blob) for i in range(20)], zipfile.ZIP_BZIP2)
    started = time.perf_counter()
    assert extract_from_paprika(data) is None
    assert time.perf_counter() - started < 0.2


def test_decompression_budget_is_shared_across_entries() -> None:
    blob = b" " * (8 * 1024 * 1024)  # deflates to almost nothing; three of them exceed the 20 MB budget
    entries = [(f"pad{i}.json", blob) for i in range(3)] + [("r.paprikarecipe", gz_recipe())]
    assert extract_from_paprika(zip_of(entries)) is None
    assert extract_from_paprika(zip_of(entries[1:])) is not None


async def test_budget_is_shared_across_files_of_one_request() -> None:
    pad = zip_of([("pad.json", b" " * (15 * 1024 * 1024))])
    with pytest.raises(RecipeNotFound):
        await extract_recipe(text=None, url=None, files=[("a.zip", pad), ("b.zip", pad), ("c.zip", pad)])


async def test_route_text_over_cap_is_413(client: httpx.AsyncClient) -> None:
    r = await client.post("/api/recipes/parse", json={"text": "x" * (MAX_TEXT_BYTES + 10)})
    assert r.status_code == 413 and "too long" in r.json()["detail"]
    r = await client.post("/api/recipes/import", data={"text": "x" * (MAX_TEXT_BYTES + 10)})
    assert r.status_code == 413


# ---------------------------------------------------------------------------- M1: SSRF


class RecordingBackend(httpcore.AsyncMockBackend):
    def __init__(self, responses: list[bytes]) -> None:
        super().__init__(responses)
        self.connected: list[tuple[str, int]] = []

    async def connect_tcp(self, host: str, port: int, **kwargs: Any) -> httpcore.AsyncNetworkStream:
        self.connected.append((host, port))
        return await super().connect_tcp(host, port, **kwargs)


def http_response(body: bytes, status: str = "200 OK", headers: str = "") -> list[bytes]:
    return [f"HTTP/1.1 {status}\r\nContent-Length: {len(body)}\r\n{headers}\r\n".encode(), body]


async def test_connection_is_pinned_to_the_vetted_address() -> None:
    """DNS rebinding: the resolver answers a public IP when vetted, then 127.0.0.1; the vetted IP is dialled."""
    answers = [["93.184.216.34"], ["127.0.0.1"]]

    async def rebinding(_host: str) -> list[str]:
        return answers.pop(0)

    inner = RecordingBackend(http_response(b"<html>ok</html>"))
    body = await safe_fetch("http://rebind.example/recipe", resolver=rebinding, backend=PinnedBackend(inner))
    assert body == "<html>ok</html>"
    assert inner.connected == [("93.184.216.34", 80)]


async def test_redirect_hops_are_revetted() -> None:
    async def resolver(host: str) -> list[str]:
        return {"good.example": ["93.184.216.34"], "evil.example": ["127.0.0.1"]}[host]

    inner = RecordingBackend(http_response(b"", "302 Found", "Location: http://evil.example/admin\r\n"))
    with pytest.raises(UnsafeURL):
        await safe_fetch("http://good.example/", resolver=resolver, backend=PinnedBackend(inner))
    assert inner.connected == [("93.184.216.34", 80)]


async def test_unvetted_host_is_never_dialled() -> None:
    backend = PinnedBackend(RecordingBackend([]))
    with pytest.raises(httpcore.ConnectError):
        await backend.connect_tcp("internal.example", 80)


async def test_url_parsing_matches_httpx() -> None:
    async def resolver(host: str) -> list[str]:
        return {"evil.com": ["93.184.216.34"]}.get(host, ["127.0.0.1"])

    # urlsplit and httpx agree on these, and the host vetted is the host httpx dials.
    with pytest.raises(UnsafeURL):
        await vet_url("http://evil.com\\@127.0.0.1/", resolver)
    assert await vet_url("http://evil.com#@127.0.0.1/", resolver) == ("evil.com", "93.184.216.34")
    for url in ["http://[::ffff:7f00:1]/", "http://[64:ff9b::7f00:1]/", "http://[2002:7f00:1::]/", "http://0/"]:
        with pytest.raises(UnsafeURL):
            await vet_url(url, resolver)


async def test_overall_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    from shopping_server.recipes import safe_fetch as module

    monkeypatch.setattr(module, "FETCH_DEADLINE", 0.2)

    class Hanging(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            await asyncio.sleep(5)
            return httpx.Response(200)

    with pytest.raises(TimeoutError):
        await safe_fetch("https://example.com/", transport=Hanging())


async def test_fetch_errors_are_generic() -> None:
    async def failing(_url: str) -> str:
        raise httpx.ConnectError("connect to 192.0.2.9:8095 refused")

    with pytest.raises(RecipeNotFound) as info:
        await extract_recipe(text=None, url="https://example.com/r", files=[], fetch=failing)
    assert str(info.value) == "Couldn't fetch that page."


# ---------------------------------------------------------------------------- M6: import archive


def test_archive_skips_payloads_over_the_cap(tmp_path: Path) -> None:
    now = recipe_service.utcnow()
    big = [("f.bin", b"x" * (MAX_PAYLOAD_BYTES + 1))]
    assert save_payload(tmp_path, household_id="h", now=now, text=None, url=None, files=big) is None
    assert save_payload(tmp_path, household_id="h", now=now, text="Milk", url=None, files=[]) is not None


async def test_periodic_maintenance_removes_old_import_folders(env: Any, settings: Any) -> None:
    old = settings.data_dir / "imports" / "old"
    old.mkdir(parents=True)
    stamp = time.time() - 30 * 86400
    os.utime(old, (stamp, stamp))
    await env.app.state.run_maintenance()
    assert not old.exists()


# ---------------------------------------------------------------------------- M7: LLM cost


def test_llm_line_caps() -> None:
    assert within_llm_limits(["2 cups flour"] * MAX_LLM_LINES)
    assert not within_llm_limits(["2 cups flour"] * (MAX_LLM_LINES + 1))
    assert not within_llm_limits(["x" * 10_001])
    assert not within_llm_limits([])


async def test_llm_daily_quota_per_household(
    env: Any, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.app.state.settings.anthropic_api_key = "key"
    service = env.app.state.recipe_service
    service._llm_quota._limit = 3  # noqa: SLF001
    await env.app.state.household_service.update_household(env.hid, llm_cleanup=True)
    calls: list[int] = []

    async def fake(lines: list[str], *, api_key: str) -> list[Ingredient] | None:
        calls.append(len(lines))
        return [Ingredient("Cleaned", None, lines[0])]

    monkeypatch.setattr(recipe_service, "llm_cleanup", fake)
    text = "Soup\nIngredients\n2 carrots\n1 onion\n"
    names = [
        (await client.post("/api/recipes/parse", json={"text": text})).json()["ingredients"][0]["name"]
        for _ in range(5)
    ]
    assert names == ["Cleaned", "Cleaned", "Cleaned", "Carrots", "Carrots"] and len(calls) == 3

    # Too many lines: never sent to the LLM.
    calls.clear()
    service._llm_quota._limit = 100  # noqa: SLF001
    big = "Soup\nIngredients\n" + "\n".join(f"{i} carrots" for i in range(1, MAX_LLM_LINES + 2))
    assert (await client.post("/api/recipes/parse", json={"text": big})).status_code == 200
    assert calls == []


# ---------------------------------------------------------------------------- input caps


async def test_import_body_limits(client: httpx.AsyncClient) -> None:
    base = {"op_id": "o1", "group_id": "g1", "name": "Soup"}
    too_many = [{"name": f"item {i}"} for i in range(201)]
    assert (await client.post("/api/recipes/import", json={**base, "ingredients": too_many})).status_code == 422
    bad_url = {**base, "ingredients": [{"name": "Milk"}]}
    for url in ["ftp://example.com/x", "javascript:alert(1)", "https://example.com/" + "a" * 2000]:
        assert (await client.post("/api/recipes/import", json={**bad_url, "source_url": url})).status_code == 422
    r = await client.post("/api/recipes/import", json={**bad_url, "source_url": "https://example.com/soup"})
    assert r.status_code == 200


async def test_group_source_url_must_be_http(client: httpx.AsyncClient) -> None:
    op = {"op_id": "o1", "type": "group.create", "payload": {"id": "g1", "name": "G", "source_url": "javascript:x"}}
    r = await client.post("/api/ops", json={"ops": [op]})
    assert r.json()["results"][0]["status"] == "error"
    op["payload"]["source_url"] = ""
    op["op_id"] = "o2"
    assert (await client.post("/api/ops", json={"ops": [op]})).json()["results"][0]["status"] == "applied"


async def test_items_per_household_cap(env: Any, client: httpx.AsyncClient) -> None:
    env.app.state.list_service._max_items = 3  # noqa: SLF001
    ops = [{"op_id": f"o{i}", "type": "item.create", "payload": {"id": f"i{i}", "text": f"Item {i}"}} for i in range(4)]
    results = (await client.post("/api/ops", json={"ops": ops})).json()["results"]
    assert [r["status"] for r in results] == ["applied", "applied", "applied", "error"]
    assert "list is full" in results[3]["error"]
