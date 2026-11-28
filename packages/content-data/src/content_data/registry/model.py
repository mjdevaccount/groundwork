"""The `content.yaml` model -- one pydantic model, two checks: boot and CI.

`build(kinds)` returns the model for a given set of registered kinds: every source entry is a member
of a discriminated union on `kind:`, so each kind's `attributes:` is checked against the model its
plugin registered (`extra="forbid"` all the way down -- a typo'd key is a finding, never ignored).
The same model writes `content.schema.json` (`schema.py`), which the editor validates against.

What a source entry declares:
    id, kind, attributes          identity; the registered kind; that kind's typed attributes
    rights                        REQUIRED DataClass: a tier (public < owned < licensed < scraped), or
                                  {tier, private, link_required}. No default -- unclassified is refused
    cadence                       REQUIRED: {every_h, due_h, clock} or "event" (moves only on change,
                                  never judged stale). Hours are the CLOCK's (one lane model);
                                  a non-wall clock must declare due_h
    packs                         [feature.action@<major>.<minor>.<patch>] -- the prompt packs it runs; the
                                  version is pinned, so a pack bump is a reviewed edit here
    the lane fields               entrypoint, domain_tables, freshness, schedules, producers, ... --
                                  platform_kit.lanes.LaneSpec's, checked again when the domain's
                                  lane spec is built (`loader.load`)

DOMAIN-NEUTRAL. This is the CORE model: nothing in it names a domain concept, a clock or a host.
A domain subclasses `SourceBase` with its own fields (and may narrow `cadence.clock` to the clocks
it registers) and passes the subclass to `build(..., base=)` at its composition root;
`spec_fields()` is the one bridge from an entry to the domain's lane spec, extended by the subclass
the same way.

NO LANGUAGE: no templating, no expressions, no anchors/aliases.
`loader.read` refuses an alias; `ContentConfigBase` refuses a template marker in any string.
`schema_version` is checked BEFORE the model: an unknown version fails boot with its own message.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Any, ClassVar, Literal, Union

from llm_ports.provenance import DataClass
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PositiveFloat,
    PositiveInt,
    create_model,
    field_validator,
    model_validator,
)

from content_data.registry.plugins import SourceKind

SCHEMA_VERSION = 1
SUPPORTED_VERSIONS: tuple[int, ...] = (1,)
#: Markers of a templating or expression language. A string carrying one is refused: the YAML is data.
TEMPLATE_MARKERS: tuple[str, ...] = ("{{", "{%", "${", "$(", "#{")

Tier = Literal["public", "owned", "licensed", "scraped"]
_ID = r"^[a-z][a-z0-9_]*$"
_TABLE = r"^[a-z_]+\.[a-z_0-9]+$"
PACK_REF = r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*@\d+\.\d+\.\d+$"


class _Strict(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid", frozen=True)


class Rights(_Strict):
    """A DataClass spelled out: the tier, plus the two duties a bare tier leaves False."""

    tier: Tier
    private: bool = False
    link_required: bool = False


class Cadence(_Strict):
    """The lane clock model (platform-kit lanes): how often a healthy source moves its
    freshness column (`every_h`), the silence before it is STALE (`due_h`, wider than every_h), both
    in hours of `clock` -- a clock name; the DOMAIN narrows it to the clocks it registers (`wall`
    plus, say, a business-hours clock). `wall` counts every hour -- and a non-wall clock MUST declare due_h (the 36h
    stale floor is a wall-clock idea)."""

    every_h: PositiveInt | PositiveFloat  # an int stays an int (the generated doc renders it as written)
    due_h: PositiveInt | PositiveFloat | None = None
    clock: str = Field("wall", pattern=_ID)

    @model_validator(mode="after")
    def _due_is_wider(self) -> Cadence:
        if self.due_h is not None and self.due_h <= self.every_h:
            raise ValueError(
                f"due_h {self.due_h} must be WIDER than every_h {self.every_h} -- a due-window "
                "inside the cadence pages on health"
            )
        if self.clock != "wall" and self.due_h is None:
            raise ValueError(f"clock {self.clock!r} needs a due_h in its own hours")
        return self


class Freshness(_Strict):
    """The output-freshness probe: max(column) of table, optionally scoped to this source's rows of a
    shared table by `where` (one literal predicate; its alphabet is checked by the lane spec)."""

    table: str = Field(pattern=_TABLE)
    column: str = Field(pattern=r"^[a-z_][a-z_0-9]*$")
    where: str | None = None


class SourceBase(_Strict):
    """The fields every source declares. `kind` and `attributes` are narrowed per kind by `build`."""

    id: str = Field(pattern=_ID)
    kind: str
    note: str = Field(min_length=1)
    rights: Tier | Rights
    cadence: Literal["event"] | Cadence
    packs: tuple[Annotated[str, Field(pattern=PACK_REF)], ...] = ()
    entrypoint: str
    domain_tables: tuple[Annotated[str, Field(pattern=_TABLE)], ...] = Field(min_length=1)
    freshness: Freshness | None = None
    schedules: tuple[str, ...] = Field(min_length=1)
    producers: tuple[str, ...] = ()
    queues: tuple[str, ...] = ()
    rag_source: str | None = None
    heartbeat: str | None = None
    work_unit: str | None = None
    enabled_default: bool = True
    retired: str | None = None
    watched_by: tuple[str, ...] = ()

    @field_validator("packs")
    @classmethod
    def _one_version_per_pack(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        names = [ref.split("@", 1)[0] for ref in v]
        if dupes := sorted({n for n in names if names.count(n) > 1}):
            raise ValueError(f"packs {dupes} are pinned at more than one version")
        return v

    def rights_tuple(self) -> tuple[str, bool, bool]:
        r = self.rights
        return (r, False, False) if isinstance(r, str) else (r.tier, r.private, r.link_required)

    def spec_fields(self) -> dict[str, Any]:
        """The lane-spec fields this entry declares, by LaneSpec name. A domain's subclass extends it
        with its own fields; the kind's `attributes.spec_fields()` and `kind`/`transport` are the
        loader's to add."""
        tier, private, link = self.rights_tuple()
        cad, fresh = self.cadence, self.freshness
        timed = not isinstance(cad, str)
        return {
            "id": self.id,
            "entrypoint": self.entrypoint,
            "domain_tables": tuple(self.domain_tables),
            "freshness": (fresh.table, fresh.column) if fresh else None,
            "freshness_where": fresh.where if fresh else None,
            "cadence_h": cad.every_h if timed else None,  # type: ignore[union-attr]
            "clock": cad.clock if timed else "wall",  # type: ignore[union-attr]
            "due_h": cad.due_h if timed else None,  # type: ignore[union-attr]
            "schedules": tuple(self.schedules),
            "note": self.note,
            "rag_source": self.rag_source,
            "producers": tuple(self.producers),
            "queues": tuple(self.queues),
            "heartbeat": self.heartbeat,
            "enabled_default": self.enabled_default,
            "work_unit": self.work_unit,
            "retired": self.retired,
            "watched_by": tuple(self.watched_by),
            "data_class": DataClass(rights=tier, private=private, link_required=link),
        }


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, Mapping):
        return [s for k, v in value.items() for s in (*_strings(k), *_strings(v))]
    if isinstance(value, list | tuple):
        return [s for v in value for s in _strings(v)]
    return []


def template_marker(data: Any) -> tuple[str, str] | None:
    """(marker, the string holding it) for the first template/expression marker in any string or
    key of `data`, else None. ONE check for content.yaml and every pack's agent.yaml: pydantic-ai's
    AgentSpec turns a `{{` string into a Handlebars TemplateStr -- a second template language."""
    for s in _strings(data):
        if hit := next((m for m in TEMPLATE_MARKERS if m in s), None):
            return hit, s
    return None


class ContentConfigBase(_Strict):
    """The file: a schema version and the source list. Ids are unique (a list, never a mapping --
    PyYAML keeps the LAST of two equal mapping keys without a word)."""

    schema_version: int

    @model_validator(mode="before")
    @classmethod
    def _no_language(cls, data: Any) -> Any:
        if found := template_marker(data):
            raise ValueError(
                f"template/expression marker {found[0]!r} in {found[1][:80]!r} -- content.yaml is "
                "data, never a language"
            )
        return data

    @field_validator("schema_version")
    @classmethod
    def _known_version(cls, v: int) -> int:
        if v not in SUPPORTED_VERSIONS:
            raise ValueError(f"schema_version {v} is not one this code reads {SUPPORTED_VERSIONS}")
        return v

    @model_validator(mode="after")
    def _unique_ids(self) -> ContentConfigBase:
        ids = [s.id for s in getattr(self, "sources", ())]
        if dupes := sorted({i for i in ids if ids.count(i) > 1}):
            raise ValueError(f"source ids declared more than once: {dupes}")
        return self


def _member(kind: SourceKind, base: type[SourceBase]) -> type[SourceBase]:
    attrs = kind.attributes
    try:
        attrs()
        attr_field: Any = (attrs, Field(default_factory=attrs))
    except Exception:
        attr_field = (attrs, ...)
    return create_model(
        f"Source_{kind.name}",
        __base__=base,
        __doc__=f"A `{kind.name}` source ({kind.plugin}).",
        kind=(Literal[kind.name], ...),  # type: ignore[arg-type]
        attributes=attr_field,
    )


def build(kinds: Mapping[str, SourceKind], *, base: type[SourceBase] = SourceBase) -> type[ContentConfigBase]:
    """The `content.yaml` model over exactly these kinds, each source a `base` (the domain's
    SourceBase subclass, passed at its composition root). Raises ValueError on an empty kind set."""
    if not kinds:
        raise ValueError("no source kinds registered -- the built-in kinds plugin did not load")
    members = tuple(_member(kinds[k], base) for k in sorted(kinds))
    entry: Any = (
        Annotated[Union[members], Field(discriminator="kind")]  # noqa: UP007 -- a runtime tuple
        if len(members) > 1
        else members[0]
    )
    return create_model(
        "ContentConfig",
        __base__=ContentConfigBase,
        __doc__="content.yaml: every content source as data.",
        sources=(tuple[entry, ...], ...),
    )
