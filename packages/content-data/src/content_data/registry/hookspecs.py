"""The content plane's plugin hooks -- code enters the content registry BY NAME, never by class path.

Modelled on simonw/llm `llm/hookspecs.py`
(`register_models(register)`): a hook receives a `register` callable and calls it once per thing it
contributes, so a plugin never touches the registry's internals and the registry owns the guard
(a duplicate kind or pack root RAISES there, in `plugins.py`, naming both plugins).

    register_sources(register)   register(SourceKind(name, attributes_model, transport, normalize)) -- a
                                 KIND (plugins.SourceKind; ONE object per call, the shape
                                 platform_kit.plugins.collect stores): the name `content.yaml` writes in
                                 `kind:`, the pydantic model its
                                 `attributes:` must satisfy (extra="forbid"), and the transport the
                                 lane declares. The registry builds a discriminated union over every
                                 registered kind, so a private adapter's attributes are validated
                                 by the same boot and CI check as the built-ins. `normalize(raw, *,
                                 source_id, data_class) -> ContentItem` is the kind's OFFLINE
                                 normalizer, which the per-source fixture test runs.
    register_packs(register)     register(root) -- a directory of prompt packs
                                 (`<root>/<feature.action>/pack.yaml`, llm-ports' frozen-sha packs).
                                 `packs: [name@version]` in content.yaml resolves against these.

Pure declarations: no I/O here.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pluggy

#: The project name pluggy keys markers by AND the entry-point group plugins are discovered under.
PROJECT = "content_data"

hookspec: pluggy.HookspecMarker = pluggy.HookspecMarker(PROJECT)
hookimpl: pluggy.HookimplMarker = pluggy.HookimplMarker(PROJECT)


@hookspec
def register_sources(register: Callable[..., Any]) -> None:
    """Register source kinds: `register(SourceKind(...))` once per kind."""


@hookspec
def register_packs(register: Callable[..., Any]) -> None:
    """Register prompt-pack roots: `register(root)` per directory of packs."""
