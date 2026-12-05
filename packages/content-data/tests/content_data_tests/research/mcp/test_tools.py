"""routers.tools: the roster, its schemas and the consumer's text, without the HTTP stack."""

from __future__ import annotations

from typing import Any

from content_data.research.mcp.routers.tools import DESCRIPTIONS, build_server
from content_data.research.mcp.usecases.relay import Relay


class _Up:
    async def post(self, path: str, body: dict[str, Any], timeout_s: float) -> tuple[int, dict[str, Any]]:
        raise AssertionError("listing tools calls nothing upstream")

    async def get_status(self, path: str, timeout_s: float) -> int:
        raise AssertionError


async def test_three_tools_and_no_caller_or_context_in_any_schema() -> None:
    server = build_server(Relay(_Up()), name="n", instructions="i")
    tools = {t.name: t for t in await server.list_tools()}
    assert set(tools) == {"search", "reddit", "evidence"}
    for t in tools.values():
        props = t.input_schema.get("properties", {})
        assert "caller" not in props
        assert "ctx" not in props
    assert tools["search"].input_schema["properties"]["max_results"]["maximum"] == 25
    assert tools["evidence"].input_schema["properties"]["k"]["maximum"] == 12
    assert tools["search"].description == DESCRIPTIONS["search"]


async def test_a_consumer_overrides_one_description_and_keeps_the_rest() -> None:
    server = build_server(Relay(_Up()), name="n", instructions="i", descriptions={"reddit": "PARKED: use search"})
    tools = {t.name: t for t in await server.list_tools()}
    assert tools["reddit"].description == "PARKED: use search"
    assert tools["evidence"].description == DESCRIPTIONS["evidence"]
