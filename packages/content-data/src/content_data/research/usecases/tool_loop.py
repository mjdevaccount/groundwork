"""tool_loop -- the web research loop (a `-web` model alias) on the llm-ports Chat port.

A DECLARED synchronous LLM plane (a caller is waiting, so never a queued work market): the consumer
hands in a `WebPlane` -- its role, its prompt pack's renderer, its turn streamer and its trace scope --
and the library (`llm_ports.call.stream`) runs each tool round (model -> tools -> model). This module
keeps the request shape around those rounds:

  1. the client's system message + the per-request suffix (the pack's `prompt`, which carries the
     caller's `today`); recalled PRIOR RESEARCH as a USER turn, never system (a wrong prior once
     re-persisted itself verbatim 40 minutes later), and only priors that cleared the rerank floor
     (`MemoryRecall`);
  2. turns of up to `MAX_TOOL_ROUNDS + 1` model requests in all, each turn bounded by what is left of
     `LOOP_DEADLINE_S - SYNTH_RESERVE_S`, so the synthesis below always has its reserve;
  3. the PUNT GATE between turns: a final answer with no research, or ungrounded text that refuses, is
     rejected with the pack's `nudge` and another turn is forced (at most `MAX_FORCE_TOOL`, only with
     `FORCE_HEADROOM_S` left) -- an unsearched refusal is not an answer;
  4. SYNTHESIS, thinking OFF, no tools, one model request: when the turns ran out (rounds, deadline or
     a failed turn -- the research gathered so far is NOT thrown away), the answer came back blank or
     length-cut, or the client asked for `response_format` (grammar on the synthesis pass only: a schema
     grammar would break tool-call JSON). max_tokens is clamped BOTH ways: a small model's
     --n-predict is only a default a request can exceed, and an unclamped ask exhausts the KV pool;
  5. never a blank answer (`NO_ANSWER`); `sources` = the URLs the loop actually READ; the answer is
     stored to research memory (fail open; the repo refuses short and parenthesised answers).

The pack's four templates are `prompt` (today=), `memory` (entries=), `nudge` and `final` (concise=).

TELEMETRY. The consumer's `stream` owns the per-turn generation trace; `scope()` wraps the whole
request (the consumer's category context). Here: structlog `research_web_done` (how, tools used,
seconds, sources), `research_web_punt_blocked`, `research_web_turn_failed`,
`research_web_synthesis_failed`; a failed memory store is `content_data.observe.degraded`, so the
host's unit of work says "finished, and ate an error".
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import time
from collections.abc import AsyncGenerator, Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field, replace
from typing import Any

import structlog
from llm_ports.call.graders import is_grounded, ungrounded_refusals
from llm_ports.call.roles import Role
from llm_ports.ports import Finished, Generated, Message, Part, StreamEvent, Tool, ToolCallFinished, ToolCallStarted

from content_data.observe import degraded
from content_data.research.domain import web_prompts as W
from content_data.research.usecases.inflight import Record
from content_data.research.usecases.recall import MemoryRecall
from content_data.research.usecases.web_tools import Toolbox, WebTools

log: Any = structlog.get_logger("research.tool_loop")

#: `stream(role, *, messages, tools, system)` -> the turn's events, `Finished` last and exactly once.
Streamer = Callable[..., AsyncGenerator[StreamEvent]]


@dataclass(frozen=True)
class WebPlane:
    """The consumer's side of the plane: everything model-facing the loop does not decide.

    role     the declared role (its tier, category, pack); each turn `replace`s its per-call knobs
    render   `render(template, **kw) -> str` over the role's prompt pack
    stream   one turn: the consumer's `llm_ports.call.stream` with its chat, clock and trace hooks
    scope    a context entered around the whole request (the consumer's category context)
    """

    role: Role
    render: Callable[..., str]
    stream: Streamer
    scope: Callable[[], AbstractContextManager[Any]] = contextlib.nullcontext


def is_punt(content: str, tools_used: int) -> bool:
    """A SUBSTANCE test, not a substring test: no research, or ungrounded text that refuses."""
    c = (content or "").strip()
    if not c or tools_used == 0:
        return True
    if is_grounded(c):
        return False
    return bool(ungrounded_refusals(c)) or bool(W.LOOP_PUNT_RE.search(c))


def _user(text: str) -> Message:
    return Message("user", (Part("text", text=text),))


@dataclass(frozen=True)
class WebRequest:
    """The OpenAI-shaped body, read once (unknown keys ignored)."""

    model: str
    messages: Sequence[dict[str, Any]]
    max_tokens: int = W.DEFAULT_MAX_TOKENS
    temperature: float = W.DEFAULT_TEMPERATURE
    thinking: bool = True
    response_format: dict[str, Any] | None = None

    @classmethod
    def from_body(cls, body: dict[str, Any]) -> WebRequest:
        ctk = body.get("chat_template_kwargs")
        thinking = ctk.get("enable_thinking", True) if isinstance(ctk, dict) else True
        rf = body.get("response_format")
        return cls(
            model=str(body.get("model")),
            messages=list(body.get("messages") or []),
            max_tokens=int(body.get("max_tokens") or W.DEFAULT_MAX_TOKENS),
            temperature=float(body.get("temperature", W.DEFAULT_TEMPERATURE)),
            thinking=bool(thinking),
            response_format=rf if isinstance(rf, dict) else None,
        )

    def question(self) -> str:
        return next((str(m.get("content") or "") for m in reversed(self.messages) if m.get("role") == "user"), "")

    def system_and_history(self, suffix: str) -> tuple[str, tuple[Message, ...]]:
        """The client's system text (or the default persona) + `suffix`, and its user/assistant turns."""
        first = self.messages[0] if self.messages else {}
        system = (str(first.get("content") or "") if first.get("role") == "system" else W.DEFAULT_SYSTEM) + suffix
        turns = tuple(
            Message(m["role"], (Part("text", text=str(m.get("content") or "")),))
            for m in self.messages
            if m.get("role") in ("user", "assistant")
        )
        return system, turns


@dataclass
class _Run:
    req: WebRequest
    tools: WebTools
    system: str
    history: tuple[Message, ...]
    started: float
    usage: dict[str, int] = field(default_factory=lambda: {"prompt_tokens": 0, "completion_tokens": 0})

    def add(self, res: Generated[Any]) -> None:
        for k, src in (("prompt_tokens", "input"), ("completion_tokens", "output")):
            n = (res.usage or {}).get(src)
            if isinstance(n, int):  # an unmeasured count is skipped, never counted as 0 tokens
                self.usage[k] += n


class WebLoop:
    """One web research request at a time per `run` call; the instance is shared across requests.

    `today` is REQUIRED: the date the pack's prompt tells the model is the consumer's to decide
    (its market's time zone), never this library's local clock.
    """

    def __init__(
        self,
        toolbox: Toolbox,
        memory: MemoryRecall,
        plane: WebPlane,
        *,
        today: Callable[[], dt.date],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.toolbox = toolbox
        self.memory = memory
        self.plane = plane
        self.today = today
        self.clock = clock

    async def run(self, req: WebRequest, rec: Record | None = None) -> dict[str, Any]:
        """One web request -> the OpenAI chat.completion body plus `sources` (module docstring)."""
        with self.plane.scope():
            run = await self._prepare(req)
            text, how = await self._loop(run, rec)
        content = text if text.strip() else W.NO_ANSWER
        fetched = run.tools.fetched()
        try:
            await asyncio.to_thread(self.memory.store, req.model, req.question(), content, fetched)
        except Exception as exc:  # memory must never break the request path
            log.warning("research_memory_store_failed", err=repr(exc)[:200])
            degraded(f"research memory store failed: {str(exc)[:120]}")
        log.info(
            "research_web_done",
            model=req.model,
            how=how,
            tools_used=run.tools.used,
            seconds=round(self.clock() - run.started, 1),
            sources=len(fetched),
        )
        u = run.usage
        return {
            "id": f"research-{rec.id if rec else 0}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": req.model,
            "sources": fetched,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
            "usage": {**u, "total_tokens": u["prompt_tokens"] + u["completion_tokens"]},
        }

    async def _prepare(self, req: WebRequest) -> _Run:
        question = req.question()
        system, history = req.system_and_history(self.plane.render("prompt", today=self.today().isoformat()))
        recalled = await asyncio.to_thread(self.memory.recall, question)
        entries = W.memory_entries(recalled)
        if entries:
            log.info("research_memory_recalled", n=entries.count("] Q: "))
            history = (_user(self.plane.render("memory", entries=entries)), *history)
        return _Run(req, WebTools(self.toolbox, last_query=question), system, history, self.clock())

    def _left(self, run: _Run) -> float:
        return W.LOOP_DEADLINE_S - W.SYNTH_RESERVE_S - (self.clock() - run.started)

    async def _loop(self, run: _Run, rec: Record | None) -> tuple[str, str]:
        steps_left, forced, turn = W.MAX_TOOL_ROUNDS + 1, 0, 0
        while steps_left > 0 and self._left(run) > 0:
            turn += 1
            left = self._left(run)
            if rec:
                rec.tick(f"turn {turn}: calling model ({run.req.model})", turn)
            role = replace(
                self.plane.role,
                timeout_s=left,
                max_steps=steps_left,
                thinking=run.req.thinking,
                temperature=run.req.temperature,
                max_tokens=min(run.req.max_tokens, W.TOOL_ROUND_MAX_TOKENS),
            )
            res, made = await self._turn(role, run, run.history, run.tools.tools(left))
            run.history = (*run.history, *made)
            steps_left -= res.steps or 1
            if res.failure is not None and res.failure.provider_code == "max_steps":
                break  # out of rounds: synthesize from what was gathered
            if res.outcome not in ("ok", "truncated"):
                log.warning("research_web_turn_failed", turn=turn, outcome=res.outcome, reason=res.reason)
                break
            text = str(res.value or "")
            if (
                is_punt(text, run.tools.used)
                and forced < W.MAX_FORCE_TOOL
                and self._left(run) > W.FORCE_HEADROOM_S
                and steps_left > 0
            ):
                forced += 1
                log.info("research_web_punt_blocked", tools_used=run.tools.used, forced=forced)
                if rec:
                    rec.tick(f"turn {turn}: blocked punt -> forcing tool use ({forced}/{W.MAX_FORCE_TOOL})")
                run.history = (*run.history, _user(self.plane.render("nudge")))
                continue
            if text.strip() and res.outcome == "ok" and run.req.response_format is None:
                return text, "answered"
            return await self._synthesize(run, rec, concise=True), "resynthesized"
        return await self._synthesize(run, rec, concise=False), "synthesized"

    async def _synthesize(self, run: _Run, rec: Record | None, *, concise: bool) -> str:
        """The final answer, thinking OFF, no tools, ONE request bounded by what is left of the deadline."""
        if rec:
            rec.tick("synthesizing answer")
        left = max(W.SYNTH_MIN_S, W.LOOP_DEADLINE_S - (self.clock() - run.started))
        rf = run.req.response_format
        role = replace(
            self.plane.role,
            timeout_s=left,
            max_steps=1,
            thinking=False,
            temperature=run.req.temperature,
            max_tokens=min(max(run.req.max_tokens, W.SYNTH_MIN_TOKENS), W.MAX_OUTPUT_TOKENS),
            settings={"extra_body": {"response_format": rf}} if rf else {},
        )
        prompt = _user(self.plane.render("final", concise=concise))
        res, _ = await self._turn(role, run, (*run.history, prompt), ())
        if res.outcome not in ("ok", "truncated"):
            log.warning("research_web_synthesis_failed", outcome=res.outcome, reason=res.reason)
        return str(res.value or "")

    async def _turn(
        self, role: Role, run: _Run, history: tuple[Message, ...], tools: tuple[Tool, ...]
    ) -> tuple[Generated[Any], tuple[Message, ...]]:
        """One Chat turn. The new messages are the library's when it returns them, else rebuilt from the
        tool events seen (a turn cut by the deadline keeps the research it did for the synthesis)."""
        calls: dict[str, ToolCallStarted] = {}
        rebuilt: list[Message] = []
        res: Generated[Any] | None = None
        events = self.plane.stream(role, messages=history, tools=tools, system=run.system)
        async with contextlib.aclosing(events):
            async for ev in events:
                if isinstance(ev, ToolCallStarted):
                    calls[ev.call_id] = ev
                elif isinstance(ev, ToolCallFinished) and ev.call_id in calls:
                    c = calls[ev.call_id]
                    rebuilt += [
                        Message("assistant", (Part("tool_call", call_id=c.call_id, name=c.name, args=c.args),)),
                        Message(
                            "tool",
                            (
                                Part(
                                    "tool_result",
                                    text=ev.output.content,
                                    call_id=c.call_id,
                                    name=c.name,
                                    untrusted=True,
                                ),
                            ),
                        ),
                    ]
                elif isinstance(ev, Finished):
                    res = ev.result
        if res is None:  # the stream contract says Finished is last and exactly once
            raise RuntimeError("WebPlane.stream ended without Finished")
        run.add(res)
        return res, tuple(res.messages) or tuple(rebuilt)
