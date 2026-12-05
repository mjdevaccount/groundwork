"""The endpoint's three tools: argument schemas in, one `Relay.call` out.

HTTP-only by the routers rule: each tool validates its arguments (the JSON schema the SDK derives
from the annotations -- a bad value never reaches the middleware), reads the caller the guard
stamped, and hands the body to the relay. A `RelayError` becomes the MCP `ToolError` the client sees.
`caller` is never a tool argument: the schema has no such property, and the relay overwrites one.

The server's name, its instructions and any tool's description are the consumer's: a deployment
says what its middleware is and which engines it has parked.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from content_data.research.mcp.domain import bounds
from content_data.research.mcp.domain.bounds import (
    Category,
    EngineName,
    Rank,
    Recency,
    RedditSort,
)
from content_data.research.mcp.usecases.relay import Relay, RelayError

#: Each tool's description unless the consumer overrides it.
DESCRIPTIONS: Mapping[str, str] = {
    "search": (
        "Web search through the research middleware (SearXNG + rerank). Returns {query, "
        "results:[{title,url,snippet,published,flag}], ...}. No language model is called."
    ),
    "reddit": (
        "Reddit posts, logged out, in Reddit's own order. `query` is topic words (post search), "
        "`r/<sub>` (that subreddit's feed), `r/popular` (the front page), or a post -- its URL or "
        "`r/<sub>/comments/<id>` -- for that thread's top-level comments. Same {query, results, "
        "...} shape as `search`. A middleware that parks these engines refuses with its reason."
    ),
    "evidence": (
        "Search, fetch the top pages and return ranked, dated text spans: {query, spans:[...], "
        "n_search, n_fetched, ...}. No language model is called."
    ),
}


def _caller(ctx: Context) -> str:
    request = ctx.request_context.request
    state = getattr(request, "state", None) if request is not None else None
    return str(getattr(state, "mcp_caller", "") or "")


async def _call(
    relay: Relay, ctx: Context, tool: str, path: str, body: dict[str, Any], timeout_s: float
) -> dict[str, Any]:
    try:
        return await relay.call(_caller(ctx), tool, path, body, timeout_s)
    except RelayError as e:
        raise ToolError(str(e)) from None


def build_server(
    relay: Relay,
    *,
    name: str,
    instructions: str,
    descriptions: Mapping[str, str] | None = None,
) -> MCPServer:
    """The MCP server with `search`, `reddit` and `evidence`, each relayed through `relay`."""
    text = {**DESCRIPTIONS, **(descriptions or {})}
    server = MCPServer(name, instructions=instructions)

    @server.tool(description=text["search"])
    async def search(  # pyright: ignore[reportUnusedFunction]
        query: Annotated[str, Field(min_length=1, max_length=500)],
        ctx: Context,
        recency: Annotated[
            Recency | None,
            Field(description="Restrict to recent results (time_range on the chosen category)."),
        ] = None,
        category: Annotated[
            Category | None,
            Field(
                description=(
                    "Any SearXNG category; default general. Common: general, news, it, science, "
                    "'social media', 'scientific publications', 'q&a', repos, packages, videos, "
                    "books, images, map. An unknown name is refused with the full list."
                )
            ),
        ] = None,
        engines: Annotated[
            list[EngineName] | None,
            Field(
                max_length=10,
                description=(
                    "Run exactly these SearXNG engines by registry name (e.g. ['hackernews'], "
                    "['arxiv', 'openalex'], ['duckduckgo news']); disabled engines run when named, "
                    "except PARKED ones, which are refused with the reason. Overrides the "
                    "category's engine set. An unknown name is refused."
                ),
            ),
        ] = None,
        rank: Annotated[
            Rank | None,
            Field(
                description=(
                    "Order of the hits. relevance (default): reranked by text match, at most 8. "
                    "newest: by published date, undated last. source: the engines' own order. "
                    "newest/source return up to 25."
                )
            ),
        ] = None,
        max_results: Annotated[
            int,
            Field(
                ge=1,
                le=25,
                description="At most 8 under relevance (the middleware clamps); up to 25 otherwise.",
            ),
        ] = 5,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "query": query,
            "recency": recency,
            "category": category,
            "engines": engines,
            "rank": rank,
            "max_results": max_results,
        }
        return await _call(relay, ctx, "search", "/search", body, bounds.SEARCH_TIMEOUT_S)

    # PARKED engines are refused by the MIDDLEWARE with their reason (its one definition), so a
    # parked call still goes through the relay: one log line, one ledger row.
    @server.tool(description=text["reddit"])
    async def reddit(  # pyright: ignore[reportUnusedFunction]
        query: Annotated[str, Field(min_length=1, max_length=300)],
        ctx: Context,
        sort: Annotated[
            RedditSort | None,
            Field(
                description=(
                    "Reddit's ordering. Default: hot for r/<sub> and r/popular, relevance for topic "
                    "words, top for a thread; a sort the lane cannot take falls back to that "
                    "lane's default."
                )
            ),
        ] = None,
        window: Annotated[
            Recency | None,
            Field(
                description=(
                    "Time window. For top it is Reddit's own t=; for every sort, a row dated before "
                    "it is dropped -- leave it unset when reading a thread."
                )
            ),
        ] = None,
        limit: Annotated[int, Field(ge=1, le=25)] = 15,
    ) -> dict[str, Any]:
        # The engine reads `sort:<name>` from the query; rank=source keeps Reddit's order.
        body: dict[str, Any] = {
            "query": f"{query} sort:{sort}" if sort else query,
            "engines": list(bounds.REDDIT_ENGINES),
            "recency": window,
            "rank": "source",
            "max_results": limit,
        }
        return await _call(relay, ctx, "reddit", "/search", body, bounds.SEARCH_TIMEOUT_S)

    @server.tool(description=text["evidence"])
    async def evidence(  # pyright: ignore[reportUnusedFunction]
        query: Annotated[str, Field(min_length=1, max_length=500)],
        ctx: Context,
        k: Annotated[int, Field(ge=1, le=12, description="Spans to return.")] = 6,
        fetch_top: Annotated[int, Field(ge=0, le=5, description="Pages to fetch.")] = 3,
        asof: Annotated[
            str | None,
            Field(
                pattern=r"^\d{4}-\d{2}-\d{2}$",
                description="Drop spans dated after this day (YYYY-MM-DD).",
            ),
        ] = None,
        recency: Recency = "week",
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "query": query,
            "k": k,
            "fetch_top": fetch_top,
            "asof": asof,
            "recency": recency,
        }
        return await _call(relay, ctx, "evidence", "/evidence", body, bounds.EVIDENCE_TIMEOUT_S)

    return server
