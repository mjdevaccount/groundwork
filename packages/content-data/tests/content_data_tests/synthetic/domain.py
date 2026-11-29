"""A synthetic domain, `house`, composed from content-data alone.

It proves the library is a library: a domain brings its own source model (a `SourceBase` subclass
with one field of its own), its own lane spec (a `LaneSpec` that carries what `spec_fields()` adds),
and its own kind by plugin -- and the core loads, validates and conforms it with nothing else
installed. Everything here is the DOMAIN's; nothing in `content_data` names it.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from llm_ports.provenance import ContentItem, DataClass
from pydantic import Field

from content_data.registry import loader, plugins
from content_data.registry.hookspecs import hookimpl
from content_data.registry.kinds import KindAttributes
from content_data.registry.model import SourceBase
from platform_kit.lanes.spec import LaneSpec

HERE = Path(__file__).resolve().parent
CONTENT_YAML = HERE / "content.yaml"
FIXTURES = HERE / "fixtures"


class HouseSource(SourceBase):
    """The house domain's source model: the core fields plus the room a source watches."""

    room: str | None = Field(default=None, pattern=r"^[a-z_]+$")


@dataclass(frozen=True)
class HouseSpec(LaneSpec):
    """The house domain's lane spec: LaneSpec plus the two fields the core's `spec_fields()` adds."""

    data_class: DataClass | None = None
    rag_source: str | None = None


class MeterAttributes(KindAttributes):
    """A `meter` source's attributes: which meter, in what unit."""

    meter_id: str = Field(pattern=r"^[a-z0-9_]+$")
    unit: str = "kwh"


def normalize_meter(raw: Mapping[str, Any], *, source_id: str, data_class: DataClass) -> ContentItem:
    """A recorded meter reading -> one item: `{"reading_id", "read_at", "value", "note"}`."""
    return ContentItem(
        kind=source_id,
        id=str(raw["reading_id"]),
        data_class=data_class,
        as_of=dt.datetime.fromisoformat(raw["read_at"]),
        body=f"{raw['value']} {raw.get('note', '')}".strip(),
        uses=(source_id,),
    )


class _HouseKinds:
    """The domain's built-in plugin: one kind, `meter`."""

    @hookimpl
    def register_sources(self, register: Callable[..., Any]) -> None:
        register(plugins.SourceKind("meter", MeterAttributes, transport="api", normalize=normalize_meter))


BUILTINS: tuple[tuple[str, object], ...] = (("house_kinds", _HouseKinds()),)


def load(path: Path = CONTENT_YAML) -> loader.Loaded:
    """The house registry, pinned to no entry point ("" = none): only the core's and its own kinds."""
    return loader.load(path, base=HouseSource, spec=HouseSpec, pin="", builtins=BUILTINS)
