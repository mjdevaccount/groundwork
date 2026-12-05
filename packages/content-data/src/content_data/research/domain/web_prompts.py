"""web_prompts -- the research loop's bounds, fallback texts, punt phrasebook and memory framing (zero I/O).

The loop's PROMPTS themselves (system suffix, final-answer instruction, punt nudge, memory preamble)
are the consumer's prompt pack, rendered through `usecases.tool_loop.WebPlane.render`. The numbers
below were each measured on a 9B model before they were kept: the punt phrasebook took false
positives 4/4 -> 1/4 and false negatives 5/5 -> 0/5; the per-round token cap bounds thinking-token
burn; the synthesis reserve keeps the last call inside the wall clock.
"""

from __future__ import annotations

import re

MAX_TOOL_ROUNDS = 4  # most wires finish in 2-3; caps the tail
LOOP_DEADLINE_S = 240.0  # HARD wall clock per request
SYNTH_RESERVE_S = 50.0  # stop STARTING rounds this long before the deadline: synthesis fits
SYNTH_MIN_S = 15.0  # the synthesis call always gets at least this long
MAX_OUTPUT_TOKENS = 16384  # the 9B's --n-predict is only a DEFAULT; a request can exceed it
SYNTH_MIN_TOKENS = 1024
DEFAULT_MAX_TOKENS = 4000
DEFAULT_TEMPERATURE = 0.3
TOOL_ROUND_MAX_TOKENS = 2000  # per intermediate round: bounds thinking-token burn
MAX_FORCE_TOOL = 2  # punts rejected per request before the loop gives up forcing
FORCE_HEADROOM_S = 12.0  # a punt is only rejected with this much loop time left
MEMORY_CONTEXT_BUDGET = 1800  # chars of recalled prior research handed to the model

DEFAULT_SYSTEM = "You are a helpful research assistant."  # the fallback persona line
NO_ANSWER = "(No answer could be composed from the research this run - please retry.)"

#: What only THIS loop treats as a punt (the library's phrasebook leaves these out on purpose:
#: grounded prose says them about a gap; on an ungrounded final answer they are giving up).
LOOP_PUNT_RE = re.compile(
    r"\bI (?:cannot|can'?t|am not able to) (?:confirm|access)"
    r"|\bno (?:relevant |specific |useful )?(?:results?|data|information) "
    r"(?:were |was )?(?:found|returned|available)",
    re.I,
)


def memory_entry(age: str, question: str, answer: str) -> str:
    """One recalled prior, as the source framed it: age, the question's head, the answer's head."""
    return f"[{age} ago] Q: {question[:200]}\nA: {answer[:900]}"


def memory_entries(recalled: list[tuple[str, str, str]], budget: int = MEMORY_CONTEXT_BUDGET) -> str:
    """The recalled priors that fit `budget` chars, in order, blank-line joined; '' when none fits."""
    parts: list[str] = []
    used = 0
    for age, q, a in recalled:
        entry = memory_entry(age, q or "", a or "")
        if used + len(entry) > budget:
            break
        parts.append(entry)
        used += len(entry)
    return "\n\n".join(parts)
