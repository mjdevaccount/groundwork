"""web_tools -- one -web request's tools: the consumer's tool specs bound to their handlers as llm-ports `Tool`s.

The tool loop itself (rounds, deadline, punt gate, synthesis) is `tool_loop.py`; this is what one
request's tools SHARE:

  * `cache`       url -> page text: dedups re-fetches inside one request (and its URLs are the
                  `sources` the response reports: what the loop actually read, never what the model typed);
  * `last_query`  the latest web_search query, so a fetch_page without a `focus` still reranks its page
                  chunks against what the model was looking for (seeded from the user's question);
  * `enrich`      the FIRST web_search auto-reads its top result (a small model punts on snippets);
  * `used`        how many tool calls actually ran -- the punt gate's "did it research at all".

The SPECS (name, description, parameters, OpenAI shape) are the consumer's (`ToolSpecs`): their text
is tuned against the consumer's model and names the consumer's corpora, so it is data the consumer
owns; the five tool NAMES are this module's contract. ORDER (measured on a 9B): the precise LOCAL
tools first, the generic web ones last -- search_signals listed dead last lost "what happened to
Tesla this week" to web_search 3/3. search_signals / search_knowledge are offered only when their
stores hold enough to answer.

Handlers run the blocking usecases on a worker thread. A tool that RAISES is an `is_error` result the
model may recover from (one failing tool never kills the whole request) and is reported through
`content_data.observe.degraded`; a tool past its `timeout_s` is cancelled by the library and shown
to the model as an error, never a dead request.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import structlog
from llm_ports.ports import Tool, ToolOutput

from content_data.observe import degraded
from content_data.research.usecases.fetch import Fetcher
from content_data.research.usecases.knowledge import Knowledge
from content_data.research.usecases.quotes import Quotes
from content_data.research.usecases.recall import SignalsSearch
from content_data.research.usecases.search_text import SearchText

log: Any = structlog.get_logger("research.web_tools")

MIN_TOOL_S = 5.0  # a tool always gets this long, even with the round's budget nearly spent
NO_KNOWLEDGE = "no matching entries in the local knowledge base - try web_search"
NO_SIGNALS = "no matching events in the local signals archive - try web_search"

Spec = Mapping[str, Any]


@dataclass(frozen=True)
class ToolSpecs:
    """The consumer's tool definitions, OpenAI shape (`{"type": "function", "function": {...}}`).
    `web` is offered LAST, in its order; its specs must name `web_search` and `fetch_page`."""

    quote: Spec
    signals: Spec
    knowledge: Spec
    web: tuple[Spec, ...]


@dataclass(frozen=True)
class Toolbox:
    """The long-lived usecases a request's tools call (built once by the middleware)."""

    search_text: SearchText
    fetcher: Fetcher
    quotes: Quotes
    signals: SignalsSearch
    knowledge: Knowledge
    specs: ToolSpecs
    #: The ledger caller a fetch_page row is written under.
    caller: str = "service"


@dataclass
class WebTools:
    box: Toolbox
    last_query: str
    enrich: bool = True
    used: int = 0
    cache: dict[str, str] = field(default_factory=dict)

    def fetched(self) -> list[str]:
        """The URLs this request actually read, in first-read order."""
        return [u for u in self.cache if isinstance(u, str) and u.startswith("http")]

    def specs(self) -> list[Spec]:
        """The offered specs in the source's ORDER (module docstring); store-backed tools only when ready."""
        docs = self.box.knowledge.stats().get("docs")  # absent when the store is unreadable: no tool
        sp = self.box.specs
        return (
            [sp.quote]
            + ([sp.signals] if self.box.signals.ready() else [])
            + ([sp.knowledge] if isinstance(docs, int) and docs > 0 else [])
            + list(sp.web)
        )

    def tools(self, budget_s: float) -> tuple[Tool, ...]:
        """The offered tools as llm-ports `Tool`s, each bounded by `budget_s` (the round's time left)."""
        out = []
        for spec in self.specs():
            fn = spec["function"]
            out.append(
                Tool(
                    name=fn["name"],
                    description=fn["description"],
                    parameters=fn["parameters"],
                    handler=self._handler(fn["name"]),
                    timeout_s=max(MIN_TOOL_S, budget_s),
                )
            )
        return tuple(out)

    def _handler(self, name: str) -> Callable[[Mapping[str, Any]], Any]:
        async def handle(args: Mapping[str, Any]) -> ToolOutput:
            self.used += 1
            if name == "web_search":
                self.last_query = str(args.get("query") or "") or self.last_query
            log.info("research_tool_call", tool=name, args={k: str(v)[:60] for k, v in args.items()})
            try:
                return ToolOutput(await asyncio.to_thread(self.call, name, dict(args)))
            except Exception as exc:  # one failing tool never kills the request: the model sees the error
                log.warning("research_tool_failed", tool=name, err=repr(exc)[:200])
                degraded(f"research tool {name} failed: {str(exc)[:120]}")
                return ToolOutput(f"tool error: {type(exc).__name__}: {exc}", is_error=True)

        return handle

    def call(self, name: str, a: dict[str, Any]) -> str:
        """Run one tool call synchronously (the source's `_exec`)."""
        if name == "web_search":
            enrich, self.enrich = self.enrich, False  # only the FIRST search auto-reads, to bound latency
            return self.box.search_text.run(
                str(a.get("query") or ""), a.get("recency"), a.get("category"), enrich=enrich, cache=self.cache
            )
        if name == "fetch_page":
            return self.box.fetcher.page(
                str(a.get("url") or ""),
                focus=a.get("focus"),
                query=self.last_query,
                cache=self.cache,
                caller=self.box.caller,
            )
        if name == "get_quote":
            return self.box.quotes.get(str(a.get("symbols") or ""))
        if name == "search_knowledge":
            return self.box.knowledge.search(str(a.get("query") or "")) or NO_KNOWLEDGE
        if name == "search_signals":
            return (
                self.box.signals.search(
                    str(a.get("query") or ""),
                    ticker=a.get("ticker"),
                    event_class=a.get("event_class"),
                    since_days=a.get("since_days") or 7,
                )
                or NO_SIGNALS
            )
        return f"unknown tool {name}"
