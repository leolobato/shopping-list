import asyncio
from types import SimpleNamespace

from shopping_server.recipes import Ingredient
from shopping_server.recipes.llm import MODEL, TOOL_NAME, llm_cleanup


class FakeMessages:
    def __init__(self, result=None, exc: Exception | None = None, delay: float = 0) -> None:
        self.result, self.exc, self.delay, self.kwargs = result, exc, delay, None

    async def create(self, **kwargs):
        self.kwargs = kwargs
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.exc:
            raise self.exc
        return self.result


def client_with(**kw) -> SimpleNamespace:
    return SimpleNamespace(messages=FakeMessages(**kw))


def tool_response(payload) -> SimpleNamespace:
    return SimpleNamespace(content=[SimpleNamespace(type="tool_use", name=TOOL_NAME, input=payload)])


LINES = ["Sauce:", "2 cups all-purpose flour, sifted"]


async def test_success() -> None:
    client = client_with(
        result=tool_response(
            {"ingredients": [{"name": "all-purpose flour", "note": "2 cups, sifted", "raw": LINES[1]}]}
        )
    )
    result = await llm_cleanup(LINES, api_key="k", client=client)
    assert result == [Ingredient("All-purpose flour", "2 cups, sifted", LINES[1])]
    kwargs = client.messages.kwargs
    assert kwargs["model"] == MODEL == "claude-haiku-5-5"
    assert kwargs["tool_choice"] == {"type": "tool", "name": TOOL_NAME}
    assert LINES[1] in kwargs["messages"][0]["content"]


async def test_null_note_and_missing_raw() -> None:
    client = client_with(result=tool_response({"ingredients": [{"name": "Salt", "note": None}]}))
    assert await llm_cleanup(["Salt"], api_key="k", client=client) == [Ingredient("Salt", None, "Salt")]


async def test_error_returns_none() -> None:
    assert await llm_cleanup(LINES, api_key="k", client=client_with(exc=RuntimeError("boom"))) is None


async def test_timeout_returns_none() -> None:
    client = client_with(result=tool_response({"ingredients": []}), delay=1)
    assert await llm_cleanup(LINES, api_key="k", client=client, timeout=0.05) is None


async def test_invalid_output_returns_none() -> None:
    for payload in (
        {},
        {"ingredients": "x"},
        {"ingredients": []},
        {"ingredients": [{"note": "1"}]},
        {"ingredients": [1]},
    ):
        assert await llm_cleanup(LINES, api_key="k", client=client_with(result=tool_response(payload))) is None


async def test_no_tool_use_block_returns_none() -> None:
    resp = SimpleNamespace(content=[SimpleNamespace(type="text", text="{}")])
    assert await llm_cleanup(LINES, api_key="k", client=client_with(result=resp)) is None


async def test_empty_lines_returns_none() -> None:
    assert await llm_cleanup([], api_key="k", client=client_with()) is None
