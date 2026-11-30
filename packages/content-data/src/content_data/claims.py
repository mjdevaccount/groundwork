"""The claim WRITER: what every claim producer hands its drafts to (content contract 1.1).

A CLAIM is one dated, gradeable thing a voice said: "X will be above Y within a horizon", "this
leans up". A content pack that reads claims out of its items contributes a `ClaimProducer` (kind
`content_claim_producer`); the HOST runs it over a `Window` and writes what it returns through its
own store with `write_claims`. The producer reads and drafts; this module decides what is written,
so every producer agrees on what `written`, `dup` and `refused` mean.

    batch = await producer.claims(Window.nightly(now), ports={"session": s})
    run = await write_claims(producer, batch, write=store.record)   # ClaimRun: the summary

THE RULES, ONCE (they were copied per producer before):
- **A voice id** is the producer's `voice_prefix` then dot-separated slugs (`voice_id`): lowercase,
  `[a-z0-9-]` only, `unknown` for an empty part. A producer writes only under its own prefix; a
  model swap or a new author is a new voice, so one record is never blended into another.
- **Idempotent.** The store writes a draft at most once per `(author, subject, kind, key)`: `key`
  is the producer's CONTENT key (what was said, by value), so a re-read window writes nothing and every
  draft of it counts as `dup`. `write` returns True when it wrote, False when the claim was
  already recorded.
- **The nightly window** reaches back `NIGHTLY_WINDOW`: a re-read costs nothing, so a run that
  missed up to ~13 nights loses nothing.
- **Evidence or nothing.** A draft with no evidence, an empty quote, a naive time, a kind its
  producer did not declare, or an author outside its prefix is REFUSED, counted by reason and
  never written; the run is marked degraded (`content_data.observe`), because a refusal here is a
  producer bug its own abstention counts did not catch. The model reads; code decides.
- **Abstentions are declared** (content 1.6, the grounding counter). A producer's checks decline
  most of what it reads, each by NAME (`abstain_ungrounded_quote`: the quote is not in the item;
  `abstain_neutral`: nothing gradeable was said). `ClaimProducer.abstains` lists the names it may
  count, as `kinds` lists its kinds; the writer splits those counts out as `ClaimRun.abstained`, so
  a roll-up can chart each refusal by name over time without telling an abstention from a tally by
  its spelling. A count key that SAYS abstain but is not declared marks the run degraded: a renamed
  check would otherwise move its refusals to a name nobody charts. Drafts are unaffected.

`parity_key` is the identity the strangler's parity proof compares (an old writer's claims vs a
producer's, as a multiset): who, about what, what shape, when, how long, what value.

Stdlib only: the store, the session and the clock are the host's.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from content_data import observe

__all__ = [
    "CLAIM_PRODUCER",
    "NIGHTLY_WINDOW",
    "ClaimBatch",
    "ClaimDraft",
    "ClaimProducer",
    "ClaimRun",
    "Evidence",
    "Window",
    "Write",
    "parity_key",
    "parity_multiset",
    "refusal",
    "valid_abstain",
    "valid_prefix",
    "voice_id",
    "voice_slug",
    "write_claims",
]

#: the content-contract kind a pack contributes a ClaimProducer under (content 1.1)
CLAIM_PRODUCER = "content_claim_producer"
NIGHTLY_WINDOW = timedelta(days=14)
_NOT_SLUG = re.compile(r"[^a-z0-9]+")
_VOICE = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+$")
_PREFIX = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)*$")
#: an abstention name: snake_case slugs, the word `abstain` one of them (`abstain_neutral`, `flow_abstain_no_tape`)
_ABSTAIN = re.compile(r"^([a-z0-9]+_)*abstain(_[a-z0-9]+)+$")


def valid_prefix(prefix: str) -> bool:
    """A voice prefix: one or more dot-separated `[a-z0-9-]` slugs."""
    return bool(_PREFIX.match(prefix))


def voice_slug(part: str | None) -> str:
    """One dot-free segment of a voice id: lowercase, `[a-z0-9-]` only, `unknown` when empty."""
    return _NOT_SLUG.sub("-", (part or "").lower()).strip("-") or "unknown"


def voice_id(prefix: str, *parts: str | None) -> str:
    """`prefix` then each part as a slug, dot-joined: `voice_id("p", "Model 9B", "3d")` = `p.model-9b.3d`."""
    return ".".join((prefix, *(voice_slug(p) for p in parts)))


@dataclass(frozen=True)
class Window:
    """`[since, until)`, both timezone-aware."""

    since: datetime
    until: datetime

    def __post_init__(self) -> None:
        if self.since.tzinfo is None or self.until.tzinfo is None:
            raise ValueError("Window bounds must be timezone-aware")
        if self.until <= self.since:
            raise ValueError("Window.until must be after since")

    @classmethod
    def nightly(cls, until: datetime, back: timedelta = NIGHTLY_WINDOW) -> Window:
        """The nightly re-read: `back` (default `NIGHTLY_WINDOW`) up to `until`."""
        return cls(until - back, until)


@dataclass(frozen=True)
class Evidence:
    """Where a claim was read: the source, the item in it, the verbatim span, and the producer's
    own provenance as (name, value) pairs (a fingerprint, a fetch time)."""

    source: str
    item: str
    quote: str
    detail: tuple[tuple[str, object], ...] = ()


@dataclass(frozen=True)
class ClaimDraft:
    """One claim a producer read, before the writer holds it to the rules.

    `author` is the full voice id the record ranks under (`voice_id`), `subject` what it is about
    (an entity key), `kind` its shape (`direction`, `level`, ...), `asserted_at` when it was said,
    `horizon` how long until the world settles it, `key` the producer's content key (the
    idempotency key with `author`, `subject` and `kind`), `statement` one plain sentence of it. `value` /
    `value_text` are what the resolver grades; `hedge` the verbal confidence as written;
    `extracted_by` what read it (a parser, a model role)."""

    author: str
    subject: str
    kind: str
    asserted_at: datetime
    horizon: timedelta
    key: str
    statement: str
    evidence: tuple[Evidence, ...]
    value: float | None = None
    value_text: str | None = None
    hedge: str | None = None
    extracted_by: str | None = None


@dataclass(frozen=True)
class ClaimBatch:
    """What one producer run read: the items it looked at (`rows`), its drafts, and its own
    abstentions counted by name (`abstain_no_span`: never silent)."""

    rows: int
    drafts: tuple[ClaimDraft, ...]
    counts: Mapping[str, int]


@dataclass(frozen=True)
class ClaimProducer:
    """A pack's claim reader: `claims(window, *, ports)` returns a ClaimBatch for `[window)`.
    `ports` is the host's (a session, the clock); the producer never writes, never commits.
    `kinds` are the claim kinds it drafts; `voice_prefix` the one prefix its voices live under.
    `abstains` (1.6) are the abstention names its counts may carry (`valid_abstain`); empty = the
    producer declares none, and its counts pass through as before."""

    name: str
    voice_prefix: str
    kinds: tuple[str, ...]
    claims: Callable[..., Awaitable[ClaimBatch]]
    kind: str = CLAIM_PRODUCER
    abstains: tuple[str, ...] = ()


@dataclass(frozen=True)
class ClaimRun:
    """One producer run's summary: what every admin run and nightly roll-up reports."""

    producer: str
    rows: int
    claims: int
    written: int
    dup: int
    refused: Mapping[str, int]
    counts: Mapping[str, int]
    voices: tuple[str, ...]
    #: the declared abstentions' counts (1.6), split out of `counts`; `as_dict` stays flat
    abstained: Mapping[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        """Flat: the four totals, the producer's counts, `refused_<reason>`, the sorted voices."""
        return {"rows": self.rows, "claims": self.claims, "written": self.written, "dup": self.dup,
                **self.counts, **self.abstained, **{f"refused_{k}": v for k, v in self.refused.items()},
                "voices": list(self.voices)}  # fmt: skip


#: the host's store: write one draft at most once per (author, subject, kind, key); True = written
Write = Callable[[ClaimDraft], Awaitable[bool]]


def valid_abstain(name: str) -> bool:
    """True when `name` is an abstention name: snake_case slugs with `abstain` one of them."""
    return bool(_ABSTAIN.match(name))


def _split(producer: ClaimProducer, counts: Mapping[str, int]) -> tuple[dict[str, int], dict[str, int], list[str]]:
    """(tallies, declared abstentions, undeclared names that say abstain). Undeclared is empty when
    the producer declares none: it has not adopted 1.6, and its counts pass through as before."""
    declared = set(producer.abstains)
    tallies = {k: v for k, v in counts.items() if k not in declared}
    abstained = {k: counts[k] for k in sorted(declared & set(counts))}
    stray = sorted(k for k in tallies if declared and "abstain" in k)
    return tallies, abstained, stray


def refusal(producer: ClaimProducer, d: ClaimDraft) -> str | None:
    """Why `d` may not be written for `producer`, or None. Pure."""
    if not d.evidence or not all(e.quote.strip() and e.item for e in d.evidence):
        return "no_evidence"
    if d.kind not in producer.kinds:
        return "undeclared_kind"
    if not (_VOICE.match(d.author) and d.author.startswith(producer.voice_prefix + ".")):
        return "foreign_voice"
    if d.asserted_at.tzinfo is None:
        return "naive_time"
    if not (d.subject and d.key and d.statement.strip()) or d.horizon <= timedelta(0):
        return "incomplete"
    return None


async def write_claims(producer: ClaimProducer, batch: ClaimBatch, *, write: Write) -> ClaimRun:
    """Write every admissible draft of `batch` through `write`; count the rest by reason.

    A refused draft marks the host's unit degraded and the run reports it as `refused_<reason>`;
    the summary is attached to the unit (`observe.note`). The caller commits."""
    refused: Counter[str] = Counter()
    kept: list[ClaimDraft] = []
    for d in batch.drafts:
        why = refusal(producer, d)
        if why is None:
            kept.append(d)
        else:
            refused[why] += 1
    written = 0
    for d in kept:
        if await write(d):
            written += 1
    tallies, abstained, stray = _split(producer, batch.counts)
    run = ClaimRun(producer=producer.name, rows=batch.rows, claims=len(kept), written=written,
                   dup=len(kept) - written, refused=dict(sorted(refused.items())), counts=tallies,
                   voices=tuple(sorted({d.author for d in kept})), abstained=abstained)  # fmt: skip
    if refused:
        observe.degraded(f"{producer.name}: {sum(refused.values())} claim drafts refused {dict(refused)}")
    if stray:
        observe.degraded(f"{producer.name}: undeclared abstention names {stray} (declare them in `abstains`)")
    observe.note(**{f"claims_{producer.name}": run.as_dict()})
    return run


def parity_key(d: ClaimDraft) -> tuple[str, str, str, datetime, timedelta, float | None, str | None]:
    """The parity identity: (author, subject, kind, asserted_at, horizon, value, value_text)."""
    return (d.author, d.subject, d.kind, d.asserted_at, d.horizon, d.value, d.value_text)


def parity_multiset(drafts: Iterable[ClaimDraft]) -> Counter[tuple[Any, ...]]:
    """`parity_key` as a multiset: two claim paths agree when these are equal."""
    return Counter(parity_key(d) for d in drafts)
