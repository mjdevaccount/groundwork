"""The built-in source kinds -- the core's contribution every content registry collects first.

A KIND is how a source's bytes arrive: the name `content.yaml` writes in `kind:` and the
typed `attributes:` that transport needs. One built-in kind per lane transport today
(`platform_kit.lanes.TRANSPORTS`), named identically so the generated `SourceSpec.transport` is the
kind's name. A private adapter's kind arrives as a `SourceKind`, a built-in its host hands to
`plugins.discover` or a pack's `content_source_kind`; its attributes are validated by the same union.

Each kind also registers its OFFLINE normalizer, `normalize(raw, *, source_id, data_class) ->
ContentItem`, which the conformance kit (`content_data.conformance`) runs over every source's recorded
raw input (`<fixtures>/<id>/*.json`). The gmail kinds run the REAL shaping code
(`content_data.mail.sources.gmail._shape_message`) over a recorded Gmail API message; the other
built-ins land a row their ingest already wrote, so theirs normalizes that row (`id`, `as_of`,
`body`).

`KindAttributes.spec_fields()` is the ONE bridge from a kind's attributes to the lane declaration:
the built-ins hand over the SourceSpec fields they own (`raw_dataset` for the dlt/gmail kinds), a
private kind keeps its attributes to itself (its adapter reads them from the loaded registry).
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, ClassVar

from llm_ports.provenance import ContentItem, DataClass
from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from content_data.registry.plugins import SourceKind


class KindAttributes(BaseModel):
    """Base for a kind's `attributes:` model. Strict: an unknown key fails validation."""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid", frozen=True)

    def spec_fields(self) -> dict[str, Any]:
        """The SourceSpec fields these attributes declare. Default: none."""
        return {}


class NoAttributes(KindAttributes):
    """A kind that needs nothing beyond the lane fields every source declares."""


class RawLanding(KindAttributes):
    """A kind that lands through dlt into a raw schema first (`raw_<name>`), then normalizes."""

    raw_dataset: str = Field(pattern=r"^raw_[a-z_]+$", description="the dlt raw schema it lands in")

    def spec_fields(self) -> dict[str, Any]:
        return {"raw_dataset": self.raw_dataset}


def _when(v: Any) -> dt.datetime | None:
    if v is None or v == "":
        return None
    return v if isinstance(v, dt.datetime) else dt.datetime.fromisoformat(str(v))


def normalize_gmail(raw: Mapping[str, Any], *, source_id: str, data_class: DataClass) -> ContentItem:
    """A recorded Gmail API message (`users.messages.get`, format=full) through the ingest's own
    shaping (`content_data.mail.sources.gmail._shape_message`), as one item of `source_id`."""
    from content_data.mail.sources.gmail import (
        _shape_message,  # lazy: the Google client stack loads only when used
    )

    m = _shape_message(dict(raw))
    return ContentItem(
        kind=source_id,
        id=m["msg_id"],
        data_class=data_class,
        as_of=_when(m["received_at"]),
        body=m["body_text"] or m["snippet"],
        uses=(source_id,),
    )


def normalize_record(raw: Mapping[str, Any], *, source_id: str, data_class: DataClass) -> ContentItem:
    """A row the lane landed: `id`, `as_of` (ISO), `body`. KeyError on a record missing `id`."""
    return ContentItem(
        kind=source_id,
        id=str(raw["id"]),
        data_class=data_class,
        as_of=_when(raw.get("as_of")),
        body=str(raw.get("body") or ""),
        uses=(source_id,),
    )


#: kind name -> (attributes model, offline normalizer). The name IS the lane transport
#: (platform_kit.lanes.TRANSPORTS).
BUILTIN: dict[str, tuple[type[KindAttributes], Callable[..., ContentItem]]] = {
    "gmail_label": (RawLanding, normalize_gmail),
    "gmail_query": (RawLanding, normalize_gmail),
    "dlt": (RawLanding, normalize_record),
    "scrape": (NoAttributes, normalize_record),
    "api": (NoAttributes, normalize_record),
    "computed": (NoAttributes, normalize_record),
    "web": (NoAttributes, normalize_record),
    "queue": (NoAttributes, normalize_record),
}


def builtin_kinds() -> tuple[SourceKind, ...]:
    """One `SourceKind` per entry of `BUILTIN`, in its order: the core's built-in contribution."""
    from content_data.registry.plugins import SourceKind  # plugins imports this module

    return tuple(
        SourceKind(name, attrs, transport=name, normalize=normalize) for name, (attrs, normalize) in BUILTIN.items()
    )
