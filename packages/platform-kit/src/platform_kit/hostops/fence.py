"""The server-side change fence for a box's operations API: one setting, three states, every decision recorded.

A fence that only the CLIENT asks is a fence any caller holding the credential skips. This module
makes the box the authority: each fenced route asks `decide`, which asks the site's evaluator (an
injected callable, e.g. a change-window policy), and `Recorder.record` writes the decision down
before anything runs.

ONE SETTING, read from a mode file at request time (so a release that changes it applies on the next
request, with no restart):

  off      the fence is not asked; the route runs.
  observe  (DEFAULT) asked; the route ALWAYS runs. A call the fence would refuse is recorded as
           `would_refuse` / `would_refuse_blind`: live evidence before anything is refused.
  enforce  inside the fence with no reason -> 423 {fenced: true}; a fence that could not be evaluated
           with no reason -> 503 {blind: true}; a non-blank reason crosses either.

FAIL CLOSED on the switch itself: a missing file is the default (observe); an unreadable file, bytes
that are not UTF-8, or an unknown value is ENFORCE -- a typo in a guard's switch must not open it. A
leading BOM is ignored; `#` starts a comment. A blank or whitespace reason is not a reason.

THE EVALUATOR returns a mapping: `ok` (it could look), `allowed` (the fence is open), and optionally
`decision` ({reason, next_open_window}) and `output` (why it could not look). An evaluator that raises,
or answers `ok: false`, is BLIND -- never open.

WHAT FAILS SILENTLY, WHERE IT LANDS. Every decision bumps `<prefix>_total{route,mode,outcome}` and sets
`<prefix>_last_decision_timestamp_seconds{route}` in one textfile (`platform_kit.textfile.write`, the
strict atomic writer), which a node_exporter serves and an alert rule watches from outside. A counter
write that fails is logged and never changes the verdict; a push that fails is logged and never blocks
the run. Neither the audit line nor the push carries the command text, which can hold a credential:
both carry its LENGTH and a sha8. A site that keeps the text (a private journal) logs it itself,
next to the same sha8.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from platform_kit import textfile

MODES = ("off", "observe", "enforce")
DEFAULT_MODE = "observe"

#: tier -> {"ok": bool, "allowed": bool, "decision": {...}, "output": str}
Evaluate = Callable[[str], Mapping[str, Any]]
#: (title, message) -> None; a raise is a failed push, logged
Pager = Callable[[str, str], None]

_log = logging.getLogger(__name__)


def read_mode(path: str | Path, log: logging.Logger = _log) -> str:
    """The setting, read now. Missing file = DEFAULT_MODE; unreadable, not UTF-8 or unknown = enforce."""
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return DEFAULT_MODE
    except (OSError, UnicodeDecodeError) as e:
        log.error("fence: cannot read %s (%s) -- ENFORCE", path, e)
        return "enforce"
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            if line in MODES:
                return line
            log.error("fence: %s says %r, not one of %s -- ENFORCE", path, line, MODES)
            return "enforce"
    return DEFAULT_MODE


@dataclass(frozen=True)
class Decision:
    route: str
    mode: str
    state: str  # open | fenced | blind | skipped
    outcome: str  # allowed | off | would_refuse | would_refuse_blind | refused | refused_blind | crossed
    run: bool
    status: int | None = None  # the refusal's HTTP status (run=False only)
    body: dict[str, Any] = field(default_factory=dict)
    reason: str = ""


def _state(evaluate: Evaluate, tier: str) -> tuple[str, Mapping[str, Any]]:
    try:
        rec = evaluate(tier)
    except Exception as e:  # an evaluator that raised did not look
        return "blind", {"output": f"fence raised {type(e).__name__}: {e}"}
    if not isinstance(rec, Mapping):
        return "blind", {"output": f"evaluator returned {type(rec).__name__}"}
    if not rec.get("ok"):
        return "blind", rec
    return ("open" if rec.get("allowed") else "fenced"), rec


def decide(
    route: str,
    tier: str,
    emergency: str | None,
    *,
    mode: str,
    evaluate: Evaluate,
    label: str = "the change fence",
    blind_what: str = "the fence state",
) -> Decision:
    """The verdict for one call. `mode` is `read_mode(...)`'s answer; `label` and `blind_what` name the
    fence in the refusal text the caller reads."""
    reason = (emergency or "").strip()
    if mode == "off":
        return Decision(route, mode, "skipped", "off", True, reason=reason)
    state, rec = _state(evaluate, tier)
    if state == "open":
        return Decision(route, mode, state, "allowed", True, reason=reason)
    if reason:
        return Decision(route, mode, state, "crossed", True, reason=reason)
    if mode == "observe":
        return Decision(route, mode, state, "would_refuse" if state == "fenced" else "would_refuse_blind", True)
    if state == "fenced":
        raw = rec.get("decision")
        dec: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
        why = dec.get("reason", "inside the fence")
        body = {
            "ok": False,
            "fenced": True,
            "tier": tier,
            "reason": why,
            "next_open_window": dec.get("next_open_window"),
            "output": (
                f"REFUSED by the box: {label} is closed for tier '{tier}' ({why}). Retry with "
                'emergency="<reason>" only if this truly cannot wait -- the reason is audited and pushed.'
            ),
        }
        return Decision(route, mode, state, "refused", False, 423, body)
    body = {
        "ok": False,
        "blind": True,
        "tier": tier,
        "output": (
            f"REFUSED by the box: could not determine {blind_what} (the fence could not evaluate: "
            f'{str(rec.get("output", ""))[:200]}). Failing closed; an emergency="<reason>" crosses it, '
            "audited and pushed."
        ),
    }
    return Decision(route, mode, state, "refused_blind", False, 503, body)


def sha8(what: str) -> str:
    return hashlib.sha256(what.encode("utf-8", "replace")).hexdigest()[:8]


class Recorder:
    """The record of every decision: audit line, counters, and a push for a reason that crossed.

    `directory`/`name` is the textfile the counters land in; `prefix` names the two series. Counts
    live in memory, so a restart is a counter reset (a `_total` reset is what Prometheus' `rate`
    already tolerates)."""

    def __init__(
        self,
        *,
        directory: str | Path,
        name: str,
        prefix: str,
        pager: Pager | None = None,
        title: str = "FENCE CROSSED",
        log: logging.Logger = _log,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.directory: Path = Path(directory)
        self.name: str = name
        self.prefix: str = prefix
        self.pager: Pager | None = pager
        self.title: str = title
        self.log: logging.Logger = log
        self.clock: Callable[[], float] = clock
        self._lock = threading.Lock()
        self.counts: dict[tuple[str, str, str], int] = {}
        self.last: dict[str, float] = {}

    def exposition(self) -> str:
        esc, p = textfile.escape_label, self.prefix
        out = [
            f"# HELP {p}_total server-side fence decisions by route, mode and outcome.",
            f"# TYPE {p}_total counter",
        ]
        out += [
            f'{p}_total{{route="{esc(r)}",mode="{esc(m)}",outcome="{esc(o)}"}} {n}'
            for (r, m, o), n in sorted(self.counts.items())
        ]
        out += [
            f"# HELP {p}_last_decision_timestamp_seconds when the fence last decided for a route.",
            f"# TYPE {p}_last_decision_timestamp_seconds gauge",
        ]
        out += [
            f'{p}_last_decision_timestamp_seconds{{route="{esc(r)}"}} {int(t)}' for r, t in sorted(self.last.items())
        ]
        return "\n".join(out) + "\n"

    def record(self, d: Decision, what: str) -> None:
        """At decision time, before anything runs. Never raises; never changes the verdict."""
        would = d.outcome in ("would_refuse", "would_refuse_blind")
        self.log.warning(
            "fence route=%s mode=%s state=%s outcome=%s would_refuse=%s refused=%s reason=%r sha8=%s len=%d",
            d.route, d.mode, d.state, d.outcome, str(would).lower(), str(not d.run).lower(),
            d.reason, sha8(what), len(what),
        )  # fmt: skip
        with self._lock:
            key = (d.route, d.mode, d.outcome)
            self.counts[key] = self.counts.get(key, 0) + 1
            self.last[d.route] = self.clock()
            try:
                textfile.write(self.directory, self.name, self.exposition())
            except (OSError, ValueError) as e:
                self.log.error("fence: counter not written (%s); the verdict stands", e)
        if d.outcome == "crossed" and self.pager is not None:
            msg = (
                f"{d.reason} -- {d.route}: command {len(what)} chars, sha8 {sha8(what)} "
                f"(fence {d.state}, mode {d.mode})"
            )
            try:
                self.pager(self.title, msg)
            except Exception as e:  # a pager crash is a failed push, never a failed run
                self.log.error("fence: the push FAILED: %s", e)
