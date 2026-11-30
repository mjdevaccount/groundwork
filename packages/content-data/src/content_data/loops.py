"""loops -- a learning loop declared as data, as a contribution (content 1.7).

A learning loop is five stages, each a SLOT naming what implements it and, when it writes rows,
the table and timestamp a live probe counts:

    predict   the writer of the prediction
    resolve   what turns a prediction into an outcome, and what fires it
    score     where the score lands
    consume   the decision that reads the score (a flag, a gate, a weight). A score computed and
              acted on by nothing is the status `learned_not_applied`, never a missing slot
    surface   where a person sees it (a route, a panel)

A pack contributes each loop it runs as kind `content_learning_loop`: a `LoopSpec` whose `id` is
the contribution's key in the pack's manifest (`provides.content_learning_loop`). The host joins
the contributions into its one loop registry, probes every countable slot over the loop's window
and judges a stage at zero while the stage before it wrote rows. A loop that is not declared does
not exist to the probe; a declared loop missing a stage says so in its status.

    LoopSpec(id, title, domain, status, predict, resolve=None, score=None, consume=None,
             surface=None, cadence_h=None, session_paced=False, owner="service", notes="",
             tables=())

Construction refuses a malformed spec (`ValueError`): an id that is not a kebab-case slug, a status
outside STATUSES, a `closed` or `operator_only` loop missing a stage, a `learned_not_applied` loop
with no score or consume slot, a `half` loop that does not say in `notes` what it lacks, a table
that is not `schema.table`. `domain` is the host's grouping, a free slug here: the host holds its
own list of domains. `check` holds a contribution to `loop_errors` and its key's name; one id from
two packs is the pack loader's refusal (one key, two providers).

The window a probe counts over is the loop's cadence times three, clamped to
[DEFAULT_WINDOW_H, MAX_WINDOW_H]; a session-paced loop (resolved once a session, so a closed day
leaves a gap) is widened to the host's floor, which `window_h(session_floor_h=)` takes because the
host owns the calendar.

Pure: no SQL, no clock, no I/O. The probe, the verdicts and the registry are the host's.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

__all__ = [
    "DEFAULT_WINDOW_H",
    "LEARNING_LOOP",
    "MAX_WINDOW_H",
    "PROBED_STATUSES",
    "STAGES",
    "STATUSES",
    "LoopSpec",
    "Slot",
    "loop_errors",
]

#: the contribution kind
LEARNING_LOOP = "content_learning_loop"
STAGES: tuple[str, ...] = ("predict", "resolve", "score", "consume", "surface")
#: closed               every slot present AND the score changes behaviour
#: operator_only        every slot present; the score is shown, nothing acts on it
#: learned_not_applied  the score is computed; the consume slot names the OFF switch
#: half                 at least one of resolve / score / consume is missing or has no caller
#: retired              kept for history; the probe skips it
STATUSES: tuple[str, ...] = ("closed", "operator_only", "learned_not_applied", "half", "retired")
#: the statuses a live probe counts and judges. learned_not_applied is IN: its stages write real
#: rows on real schedules, only its consume is off, and a shadow loop that stops must read stalled
PROBED_STATUSES: tuple[str, ...] = ("closed", "operator_only", "learned_not_applied")
DEFAULT_WINDOW_H = 24.0
MAX_WINDOW_H = 24.0 * 8

_ID_RX = re.compile(r"^[a-z][a-z0-9-]{2,60}$")
_DOMAIN_RX = re.compile(r"^[a-z][a-z0-9_-]{0,39}$")
_TABLE_RX = re.compile(r"^[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*$")
_COL_RX = re.compile(r"^[a-z_][a-z0-9_]*$")


@dataclass(frozen=True)
class Slot:
    """One stage. `where` is what implements it (a dotted module, a route, a flag, a panel);
    `table` + `ts_col` are what the probe counts, and come together; `where_sql` is an extra
    predicate the host's probe parses and ANDs in (a literal from the declaring module, never
    input); `trigger` is what fires it: `flow:<name>`, `daemon:<name>`, `job:<name>`, `ui`,
    `manual`, `on-demand`, or any other word the host reads."""

    where: str
    table: str | None = None
    ts_col: str | None = None
    where_sql: str | None = None
    trigger: str | None = None
    note: str = ""

    def __post_init__(self) -> None:
        if self.table is not None and not _TABLE_RX.match(self.table):
            raise ValueError(f"slot {self.where!r}: table {self.table!r} must be schema.table")
        if self.ts_col is not None and not _COL_RX.match(self.ts_col):
            raise ValueError(f"slot {self.where!r}: ts_col {self.ts_col!r} is not an identifier")
        if (self.table is None) != (self.ts_col is None):
            raise ValueError(f"slot {self.where!r}: table and ts_col come together (the probe counts by both)")

    @property
    def countable(self) -> bool:
        """Whether the probe counts this stage's rows."""
        return self.table is not None

    @property
    def work_name(self) -> str | None:
        """The run name this stage's runs are recorded under on the host's run timeline, derived
        from the trigger: `flow:resolve_due (5m)` -> `resolve_due`; `daemon:feature.action` ->
        `feature.action`; `job:replay` -> `replay`. None for any other trigger: a stage nothing
        names on the timeline is judged on its rows only."""
        t = (self.trigger or "").strip()
        for prefix in ("flow:", "daemon:", "job:"):
            if t.startswith(prefix):
                name = t[len(prefix) :].split(" ", 1)[0].strip()
                return name or None
        return None

    @property
    def on_demand(self) -> bool:
        """A stage nothing schedules (`manual`, `on-demand`) is counted but never judged: zero rows
        is nobody asking, not a stall."""
        t = (self.trigger or "").lower()
        return t.startswith(("manual", "on-demand", "on demand"))


@dataclass(frozen=True)
class LoopSpec:
    """One learning loop (see the module docstring). `cadence_h` is the expected predict cadence,
    None for an event-driven loop; `tables` are further tables the loop owns."""

    id: str
    title: str
    domain: str
    status: str
    predict: Slot
    resolve: Slot | None = None
    score: Slot | None = None
    consume: Slot | None = None
    surface: Slot | None = None
    cadence_h: float | None = None
    session_paced: bool = False
    owner: str = "service"
    notes: str = ""
    tables: tuple[str, ...] = field(default_factory=tuple)
    kind: str = LEARNING_LOOP

    def __post_init__(self) -> None:
        if not _ID_RX.match(self.id):
            raise ValueError(f"loop id {self.id!r}: kebab-case, 3-61 chars")
        if self.status not in STATUSES:
            raise ValueError(f"loop {self.id!r}: status {self.status!r} not in {STATUSES}")
        if not isinstance(self.domain, str) or not _DOMAIN_RX.match(self.domain):
            raise ValueError(f"loop {self.id!r}: domain {self.domain!r} is not a slug")
        if self.status in ("closed", "operator_only") and not (
            self.resolve and self.score and self.consume and self.surface
        ):
            raise ValueError(
                f"loop {self.id!r}: status {self.status!r} needs every slot -- declare 'half' and say what is missing"
            )
        if self.status == "learned_not_applied" and not (self.score and self.consume):
            raise ValueError(
                f"loop {self.id!r}: learned_not_applied needs a score slot and a consume slot naming the OFF switch"
            )
        if self.status == "half" and not self.notes:
            raise ValueError(f"loop {self.id!r}: a half loop must say in `notes` which stage is missing")
        for t in self.tables:
            if not _TABLE_RX.match(t):
                raise ValueError(f"loop {self.id!r}: table {t!r} must be schema.table")

    @property
    def name(self) -> str:
        """The contribution name: the loop's id."""
        return self.id

    def slot(self, stage: str) -> Slot | None:
        """The slot of one of STAGES (None when the loop has none)."""
        if stage not in STAGES:
            raise ValueError(f"stage {stage!r} not in {STAGES}")
        got: Slot | None = getattr(self, stage)
        return got

    def missing(self) -> list[str]:
        """The stages this loop declares no slot for, in STAGES order."""
        return [s for s in STAGES if self.slot(s) is None]

    def probed(self) -> bool:
        """Whether a live probe counts and judges this loop (its status is in PROBED_STATUSES)."""
        return self.status in PROBED_STATUSES

    def window_h(self, session_floor_h: float | None = None) -> float:
        """Hours the probe counts over: 3x the cadence clamped to [DEFAULT_WINDOW_H, MAX_WINDOW_H]
        (DEFAULT_WINDOW_H when event-driven). A session-paced loop is widened to
        `session_floor_h`, the host's hours back to the last session it expects a resolve in;
        None leaves the base window."""
        base = (
            DEFAULT_WINDOW_H
            if self.cadence_h is None
            else min(MAX_WINDOW_H, max(DEFAULT_WINDOW_H, 3.0 * float(self.cadence_h)))
        )
        if not self.session_paced or session_floor_h is None:
            return base
        return min(MAX_WINDOW_H, max(base, float(session_floor_h)))

    def claimed_tables(self) -> set[str]:
        """Every table the loop owns: its slots' tables and `tables`."""
        out = set(self.tables)
        for s in STAGES:
            sl = self.slot(s)
            if sl is not None and sl.table:
                out.add(sl.table)
        return out


def loop_errors(spec: LoopSpec) -> list[str]:
    """Every way `spec` breaks the kind beyond construction; empty when it holds. Construction
    already refused a malformed spec, so this holds what a subclass or a `replace` could move:
    the slot types and the title."""
    errors: list[str] = []
    if not isinstance(spec.predict, Slot):
        errors.append(f"loop {spec.id!r}: predict is a {type(spec.predict).__name__}, not a Slot")
    for stage in STAGES[1:]:
        sl = getattr(spec, stage)
        if sl is not None and not isinstance(sl, Slot):
            errors.append(f"loop {spec.id!r}: {stage} is a {type(sl).__name__}, not a Slot")
    if not isinstance(spec.title, str) or not spec.title.strip():
        errors.append(f"loop {spec.id!r}: title is empty")
    if spec.kind != LEARNING_LOOP:
        errors.append(f"loop {spec.id!r}: kind {spec.kind!r} is not {LEARNING_LOOP!r}")
    return errors
