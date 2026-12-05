"""tool_loop: the web loop on the Chat port -- punt gate, synthesis triggers, sources, memory, never blank.

The loop is driven by llm-ports' `StubChat` (a scripted model that RUNS the offered tools' real
handlers) through the library's own `llm_ports.call.stream`, on a hand-built role and a fake pack
renderer (a consumer's pack is the consumer's); the toolbox is fakes.
"""

from __future__ import annotations

import asyncio
import datetime as dt
from typing import Any, ClassVar

from llm_ports import call
from llm_ports.call.roles import Role, Tier
from llm_ports.testing import StubChat, Turn

from content_data.research.domain import web_prompts as W
from content_data.research.usecases.tool_loop import WebLoop, WebPlane, WebRequest, is_punt
from content_data.research.usecases.web_tools import Toolbox, ToolSpecs

URL = "https://example.com/report"
GROUNDED = f"Revenue was 12.4, margin 31% and units 870 ({URL})."


class TestIsPunt:
    def test_no_research_or_no_text_is_a_punt(self):
        assert is_punt("A full answer with figures 1, 2, 3 " + URL, 0)
        assert is_punt("   ", 3)
        assert is_punt(None, 3)

    def test_the_measured_punts_fire(self):
        for text in (
            "I am unable to provide the current figure.",
            "I don't have access to real-time data.",
            "As of my last update the total was unknown.",
            "The search did not return anything useful.",
            "I cannot determine which release shipped.",
        ):
            assert is_punt(text, 2), text

    def test_the_loop_only_phrases_fire_on_ungrounded_text(self):
        for text in (
            "I cannot confirm the total.",
            "I am not able to access the page.",
            "No data was found for that quarter.",
        ):
            assert is_punt(text, 2), text

    def test_a_grounded_answer_is_never_a_punt(self):
        assert not is_punt(GROUNDED + " I cannot confirm the fourth figure; the two sources disagree.", 2)

    def test_figures_inside_the_url_do_not_ground_a_refusal(self):
        assert is_punt("Please check https://example.com/2026/11/27/4410 for details.", 2)

    def test_an_honest_answer_without_refusal_words_is_not_a_punt(self):
        assert not is_punt("The page does not state the date; it was updated last week.", 2)


class _SearchText:
    def run(
        self,
        query: str,
        recency: Any = None,
        category: Any = None,
        *,
        enrich: bool = False,
        cache: dict[str, str] | None = None,
    ) -> str:
        if cache is not None:
            cache[URL] = "page"
        return f"- hit for {query}\n  url: {URL}"


class _Fetcher:
    def page(self, url: str, **kw: Any) -> str:
        return f"SOURCE: {url}\nbody"


class _Quotes:
    def get(self, symbols: str) -> str:
        return f"{symbols}: 101.5 USD"


class _Signals:
    def ready(self) -> bool:
        return False


class _Knowledge:
    def stats(self) -> dict[str, Any]:
        return {"up": True, "docs": 0}


class _Memory:
    def __init__(self, recalled: list[tuple[str, str, str]] | None = None) -> None:
        self.recalled = recalled or []
        self.stored: list[tuple[str, str, str, list[str]]] = []

    def recall(self, question: str) -> list[tuple[str, str, str]]:
        return self.recalled

    def store(self, model: str, question: str, answer: str, fetched: Any = None) -> None:
        self.stored.append((model, question, answer, list(fetched or [])))


class _Role(Role):
    TIERS: ClassVar = {"web": Tier("web", "web-model", 240.0)}


ROLE = _Role("research.web", "web")

#: A stand-in pack: each template's text is what the assertions below look for.
TEMPLATES = {
    "prompt": "\n\nToday's date is {today}.",
    "memory": "PRIOR RESEARCH from this server:\n{entries}",
    "nudge": "That answer is not acceptable yet: search first.",
    "final": "Write your final answer now (concise={concise}).",
}


def _render(template: str, **kw: Any) -> str:
    return TEMPLATES[template].format(**kw)


def _spec(name: str) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {"name": name, "description": name, "parameters": {"type": "object", "properties": {}}},
    }


SPECS = ToolSpecs(
    quote=_spec("get_quote"),
    signals=_spec("search_signals"),
    knowledge=_spec("search_knowledge"),
    web=(_spec("web_search"), _spec("fetch_page")),
)


def _loop(script: list[Turn], memory: _Memory | None = None) -> tuple[WebLoop, StubChat, _Memory]:
    chat = StubChat(script)
    mem = memory or _Memory()

    def stream(role: Role, **kw: Any) -> Any:
        return call.stream(role, chat=chat, **kw)

    box = Toolbox(_SearchText(), _Fetcher(), _Quotes(), _Signals(), _Knowledge(), SPECS)
    plane = WebPlane(ROLE, _render, stream)
    return WebLoop(box, mem, plane, today=lambda: dt.date(2026, 12, 4)), chat, mem


def _run(loop: WebLoop, **body: Any) -> dict[str, Any]:
    body = {"model": "quick-think-web", "messages": [{"role": "user", "content": "what did the fed do?"}], **body}
    return asyncio.run(loop.run(WebRequest.from_body(body)))


def _answer(resp: dict[str, Any]) -> str:
    return str(resp["choices"][0]["message"]["content"])


def _sent_text(chat: StubChat, i: int) -> str:
    return "\n".join(m.text for m in chat.requests[i].messages)


class TestLoop:
    def test_a_researched_answer_returns_with_its_fetched_sources_and_is_remembered(self):
        loop, chat, mem = _loop([Turn.tool("web_search", {"query": "fed decision"}), Turn.reply(GROUNDED)])
        resp = _run(loop)
        assert _answer(resp) == GROUNDED
        assert resp["sources"] == [URL] and resp["model"] == "quick-think-web"
        assert mem.stored == [("quick-think-web", "what did the fed do?", GROUNDED, [URL])]
        req = chat.requests[0]
        assert "Today's date is 2026-12-04" in req.system and req.system.startswith(W.DEFAULT_SYSTEM)
        assert [t.name for t in req.tools][:1] == ["get_quote"] and req.tools[-1].name == "fetch_page"
        chat.assert_spent()

    def test_an_unsearched_answer_is_rejected_and_a_tool_round_forced(self):
        loop, chat, _ = _loop(
            [
                Turn.reply("I don't have access to real-time data."),
                Turn.tool("get_quote", {"symbols": "ABC"}),
                Turn.reply(GROUNDED),
            ]
        )
        assert _answer(_run(loop)) == GROUNDED
        assert "That answer is not acceptable yet" in _sent_text(chat, 1)
        chat.assert_spent()

    def test_forcing_stops_after_max_force_tool_and_the_last_answer_stands(self):
        # once MAX_FORCE_TOOL is spent, a non-blank answer returns as-is
        punt = Turn.reply("I cannot confirm the total.")
        loop, chat, _ = _loop([punt] * (W.MAX_FORCE_TOOL + 1))
        assert _answer(_run(loop)) == "I cannot confirm the total."
        assert len(chat.requests) == W.MAX_FORCE_TOOL + 1
        chat.assert_spent()

    def test_a_blank_answer_after_forcing_is_resynthesized_without_tools(self):
        loop, chat, _ = _loop([Turn.reply("")] * (W.MAX_FORCE_TOOL + 1) + [Turn.reply(GROUNDED)])
        assert _answer(_run(loop)) == GROUNDED
        assert chat.requests[-1].tools == ()
        chat.assert_spent()

    def test_response_format_is_only_sent_on_the_synthesis_pass(self):
        rf = {"type": "json_object"}
        loop, chat, _ = _loop([Turn.tool("web_search", {"query": "fed"}), Turn.reply(GROUNDED), Turn.reply("{}")])
        assert _answer(_run(loop, response_format=rf)) == "{}"
        tool_round, synth = chat.requests[0], chat.requests[-1]
        assert "response_format" not in (tool_round.settings.get("extra_body") or {})
        assert synth.settings["extra_body"]["response_format"] == rf
        assert synth.settings["extra_body"]["chat_template_kwargs"] == {"enable_thinking": False}  # schema 1 tier

    def test_running_out_of_rounds_synthesizes_from_the_research_gathered(self):
        rounds = [Turn.tool("web_search", {"query": f"q{i}"}) for i in range(W.MAX_TOOL_ROUNDS + 1)]
        loop, chat, _ = _loop([*rounds, Turn.reply(GROUNDED)])
        assert _answer(_run(loop)) == GROUNDED
        synth = _sent_text(chat, len(chat.requests) - 1)
        assert "Write your final answer now" in synth and "did not complete" not in synth

    def test_a_blank_synthesis_never_reaches_the_client_blank(self):
        blanks = [Turn.reply("  ")] * (W.MAX_FORCE_TOOL + 1)
        loop, _, mem = _loop([Turn.tool("web_search", {"query": "fed"}), *blanks, Turn.reply("")])
        assert _answer(_run(loop)) == W.NO_ANSWER
        assert mem.stored[0][2] == W.NO_ANSWER  # the repo refuses it (parenthesised); the loop still offers

    def test_recalled_priors_go_in_as_a_user_turn_never_system(self):
        mem = _Memory([("2h", "what did the fed do last time?", "held at 4.5%")])
        loop, chat, _ = _loop([Turn.tool("web_search", {"query": "fed"}), Turn.reply(GROUNDED)], mem)
        _run(loop)
        first = chat.requests[0].messages[0]
        assert first.role == "user" and first.text.startswith("PRIOR RESEARCH from this server")
        assert "[2h ago] Q: what did the fed do last time?" in first.text
        assert "PRIOR RESEARCH" not in chat.requests[0].system

    def test_thinking_follows_the_client_on_tool_rounds(self):
        loop, chat, _ = _loop([Turn.tool("web_search", {"query": "fed"}), Turn.reply(GROUNDED)])
        _run(loop, chat_template_kwargs={"enable_thinking": False}, max_tokens=9000)
        s = chat.requests[0].settings
        assert s["extra_body"]["chat_template_kwargs"] == {"enable_thinking": False}
        assert s["max_tokens"] == W.TOOL_ROUND_MAX_TOKENS


class TestWebRequest:
    def test_the_client_system_message_keeps_its_text_and_gains_the_suffix(self):
        req = WebRequest.from_body(
            {"model": "m", "messages": [{"role": "system", "content": "Be terse."}, {"role": "user", "content": "q"}]}
        )
        system, turns = req.system_and_history("|S")
        assert system == "Be terse.|S" and [t.role for t in turns] == ["user"]
