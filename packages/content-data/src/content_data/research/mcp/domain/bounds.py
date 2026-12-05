"""PURE. The tools' argument types and the relay's limits.

Bounds mirror the middleware's own clamps, enforced as JSON schema so a bad value is refused before
it reaches the middleware's bare int(). Category and engines are NOT enums: any category or engine
the running SearXNG loads is accepted, and the middleware refuses an unknown name with the valid
list rather than silently running the general lane.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

Recency = Literal["day", "week", "month", "year"]
Category = Annotated[str, Field(min_length=1, max_length=40)]
EngineName = Annotated[str, Field(min_length=1, max_length=40)]
#: How the middleware ORDERS hits. source/newest skip the rerank and may return up to 25; relevance stays at 8.
Rank = Literal["relevance", "newest", "source"]
RedditSort = Literal["hot", "top", "new", "rising", "comments", "relevance", "controversial", "old"]

#: Both settings.yml entries of the one reddit module: `reddit` answers feeds and threads, `reddit
#: search` topic words. A middleware that parks them refuses the call with its reason.
REDDIT_ENGINES = ("reddit", "reddit search")

READY_TIMEOUT_S = 5.0  # /readyz's upstream GET; a blackbox probe usually times out at 10 s
SEARCH_TIMEOUT_S = 95.0  # middleware worst case ~80 s; Cloudflare's edge gives up at 125 s
EVIDENCE_TIMEOUT_S = 70.0  # middleware worst case >50 s
MAX_IN_FLIGHT = 4  # the middleware has no concurrency cap of its own
BUSY_WAIT_S = 15.0
