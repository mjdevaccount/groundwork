"""api -- the core content API: the reads every content pack gets without writing a route.

A host serves these paths from the kinds its packs declared (claims from `content_claim_producer`
and the claim store, voices from `content_publisher`, loop state from `content_learning_loop`). This
module is the WIRE: pydantic response models, the core path table, the OpenAPI fragment pydantic
emits for them, and the rule that a pack's own routes EXTEND the API and never redefine a core path.

    GET {prefix}/claims/{subject}   ClaimsBySubject  current claims, contradictions, their voices' record
    GET {prefix}/track_record       TrackRecord      per (voice, kind) over a window
    GET {prefix}/voices             Voices           every voice with the publisher that owns it
    GET {prefix}/loops              Loops            learning-loop state, one row per loop
    GET {prefix}/items              Items            items by source and/or subject
    GET {prefix}/probes             Probes           every declared probe's last reading

The models are the shape, never the store: a host maps its rows in (`Model.model_validate(row)`);
fields a host's row carries beyond the model are dropped, never passed through, so the core body is
the same for every host. `subject` reads a host's `symbol` column too (the one alias).

Versioned with the package; `core-api.json` beside this module is the committed fragment and the
package's tests fail when the live one drifts from it (`python -m content_data.api --write`).
Pure: pydantic only, no web framework -- a host's framework serves the paths.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Iterable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any, ClassVar

from pydantic import AliasChoices, BaseModel, ConfigDict, Field
from pydantic.json_schema import models_json_schema

__all__ = [
    "CORE_PATHS", "DEFAULT_PREFIX", "SNAPSHOT", "ClaimRead", "ClaimsBySubject", "Contradiction", "ItemRead",
    "Items", "LoopState", "Loops", "ProbeRead", "Probes", "SlotRead", "TrackRecord", "TrackRecordRow",
    "VoiceRead", "Voices", "core_paths", "openapi_fragment", "path_collisions",
]  # fmt: skip

#: where a host mounts the core paths unless it says otherwise
DEFAULT_PREFIX = "/content"
#: the committed fragment the tests hold the live one to
SNAPSHOT = Path(__file__).with_name("core-api.json")


class _Read(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)


class ClaimRead(_Read):
    """One current claim: typed, sourced and time-bounded, as the claim store holds it."""

    claim_id: int | str
    subject: str = Field(validation_alias=AliasChoices("subject", "symbol"))
    kind: str
    subkind: str | None = None
    statement: str
    value: float | None = None
    value_text: str | None = None
    horizon_min: int | None = None
    evidence: Any = None
    asserted_by: str = Field(description="the voice id (`<publisher prefix>.<rest>`)")
    source_kind: str | None = None
    confidence: float | None = None
    asserted_at: datetime
    resolved_at: datetime | None = None
    outcome: str | None = None
    score: float | None = None


class Contradiction(_Read):
    """Two current claims on one (kind, subkind) from different voices that disagree."""

    a_id: int | str
    b_id: int | str
    kind: str
    subkind: str | None = None
    a_by: str
    b_by: str
    a_value: float | None = None
    b_value: float | None = None
    a_text: str | None = None
    b_text: str | None = None


class TrackRecordRow(_Read):
    """What one (voice, kind) has earned over a window: resolved count, hit rate, Brier, and the
    hit rate's excess over its base rate with its interval."""

    asserted_by: str
    kind: str
    window_days: int
    n_resolved: int
    hit_rate: float | None = None
    brier: float | None = None
    base_hit_rate: float | None = None
    hit_excess: float | None = None
    hit_excess_lo: float | None = None
    hit_excess_hi: float | None = None
    skill_days: int | None = None
    computed_at: datetime | None = None


class ClaimsBySubject(_Read):
    subject: str = Field(validation_alias=AliasChoices("subject", "symbol"))
    n: int
    claims: list[ClaimRead]
    contradictions: list[Contradiction]
    track_record: list[TrackRecordRow]
    window_days: int


class TrackRecord(_Read):
    window_days: int
    rows: list[TrackRecordRow]


class VoiceRead(_Read):
    """A voice and the publisher it lives under (`publishers.owner_of`); `branding` is that
    publisher's display strings, never logic. A voice no publisher owns has `publisher` None."""

    voice: str
    publisher: str | None = None
    branding: dict[str, str] = Field(default_factory=dict)
    kinds: list[str] = Field(default_factory=list)
    n_claims: int | None = None


class Voices(_Read):
    n: int
    voices: list[VoiceRead]


class SlotRead(_Read):
    where: str
    table: str | None = None
    ts_col: str | None = None
    trigger: str | None = None


class LoopState(_Read):
    """One learning loop: its declared status, its five slots and, for a probed loop, the rows per
    stage inside its window and the verdict (`flowing`, `quiet`, `idle`, `stalled:<stage>`, ...)."""

    id: str
    title: str
    domain: str
    status: str
    state: str
    detail: str | None = None
    counts: dict[str, int | None] = Field(default_factory=dict)
    runs: dict[str, Any] | None = Field(default=None, description="per stage: its last scheduled run, or None")
    window_h: float | None = None
    cadence_h: float | None = None
    notes: str = ""
    slots: dict[str, SlotRead | None]


class Loops(_Read):
    n: int
    summary: dict[str, Any] = Field(default_factory=dict)
    verdict: str
    detail: str | None = None
    stalled: list[str]
    idle: list[str]
    half: list[str]
    loops: list[LoopState]


class ItemRead(_Read):
    """One content item's identity and timing: never its body (a pack's own route may serve that)."""

    item_id: str
    source: str
    subject: str | None = Field(default=None, validation_alias=AliasChoices("subject", "symbol"))
    received_at: datetime
    title: str | None = None
    data_class: str | None = None


class Items(_Read):
    n: int
    source: str | None = None
    subject: str | None = None
    items: list[ItemRead]


class ProbeRead(_Read):
    """One probe's last reading: what it counts, how many, when, and its verdict."""

    name: str
    owner: str
    verdict: str
    value: float | None = None
    detail: str | None = None
    read_at: datetime | None = None


class Probes(_Read):
    n: int
    probes: list[ProbeRead]


#: (method, path under the prefix, query parameters, response model): the core table
_CORE: tuple[tuple[str, str, tuple[str, ...], type[BaseModel]], ...] = (
    ("get", "/claims/{subject}", ("window_days",), ClaimsBySubject),
    ("get", "/track_record", ("window_days",), TrackRecord),
    ("get", "/voices", (), Voices),
    ("get", "/loops", (), Loops),
    ("get", "/items", ("source", "subject", "limit"), Items),
    ("get", "/probes", (), Probes),
)
CORE_PATHS: tuple[str, ...] = tuple(p for _, p, _, _ in _CORE)


def core_paths(prefix: str = DEFAULT_PREFIX) -> tuple[str, ...]:
    """The core paths mounted under `prefix`."""
    return tuple(prefix.rstrip("/") + p for p in CORE_PATHS)


def _shape(path: str) -> str:
    """A path with every `{param}` made one token, so `/x/{a}` and `/x/{b}` are the same path."""
    return "/".join("{}" if s.startswith("{") and s.endswith("}") else s for s in path.split("/"))


def path_collisions(pack_paths: Mapping[str, Iterable[str]], prefix: str = DEFAULT_PREFIX) -> list[str]:
    """Every pack path that redefines a core path (same shape, parameter names aside) or another
    pack's path: empty when each pack only EXTENDS the API. A host refuses a non-empty answer at boot."""
    seen: dict[str, str] = {_shape(p): "core" for p in core_paths(prefix)}
    errors: list[str] = []
    for pack in sorted(pack_paths):
        for path in sorted(set(pack_paths[pack])):
            owner = seen.setdefault(_shape(path), pack)
            if owner != pack:
                what = "core path" if owner == "core" else f"path of pack {owner!r}"
                errors.append(f"pack {pack!r}: {path} redefines a {what}")
    return errors


def openapi_fragment(prefix: str = DEFAULT_PREFIX, version: str | None = None) -> dict[str, Any]:
    """The core paths as an OpenAPI 3.1 fragment (`paths` + `components.schemas`), the schemas
    emitted by pydantic: what a host merges into its own document and snapshots."""
    from content_data import __version__

    _, defs = models_json_schema([(m, "serialization") for *_, m in _CORE], ref_template="#/components/schemas/{model}")
    paths: dict[str, Any] = {}
    for (method, path, query, model), full in zip(_CORE, core_paths(prefix), strict=True):
        params = [{"name": n, "in": "path", "required": True, "schema": {"type": "string"}}
                  for n in (s[1:-1] for s in path.split("/") if s.startswith("{"))]  # fmt: skip
        params += [{"name": n, "in": "query", "required": False, "schema": {}} for n in query]
        ref = {"$ref": f"#/components/schemas/{model.__name__}"}
        ok = {"description": "OK", "content": {"application/json": {"schema": ref}}}
        paths[full] = {method: {"operationId": f"content_{path.strip('/').split('/')[0]}", "parameters": params,
                                "responses": {"200": ok}}}  # fmt: skip
    return {
        "openapi": "3.1.0",
        "info": {"title": "content core API", "version": version or __version__},
        "paths": paths,
        "components": {"schemas": defs.get("$defs", {})},
    }


def _render() -> str:
    return json.dumps(openapi_fragment(version="snapshot"), indent=2, sort_keys=True) + "\n"


if __name__ == "__main__":  # pragma: no cover - `python -m content_data.api --write` regenerates the snapshot
    if "--write" in sys.argv:
        SNAPSHOT.write_text(_render(), encoding="utf-8", newline="\n")
    else:
        sys.exit(0 if SNAPSHOT.read_text(encoding="utf-8") == _render() else 1)
