"""Load the content plugins through `platform_kit.plugins` -- the built-ins, then every `content_data`
entry point -- LOUDLY.

The loading is platform-kit's `load()` (the plugin contract in platform-kit `docs/plugins.md`:
hookspecs before any register, built-ins by name, entry points in a sorted loop, every failure a
`PluginLoadError(group, plugin, stage)`, `check_pending`, the pin) and the hook calls are its
`collect()` (one call per plugin, in load order, never `pm.get_plugins()`).
What stays here is content's own vocabulary on top:

  * a KIND (`register_sources`) is a `SourceKind`: snake_case name, a pydantic attributes model
    with `extra="forbid"`, attributed to the plugin that registered it;
  * a PACK ROOT (`register_packs`) is a directory that exists;
  * a kind or pack root registered by two plugins RAISES naming both (`stage="duplicate"`).

BUILT-INS ARE THE CALLER'S. The core ships one (`kinds`, the built-in kinds, always first); a
domain passes its own at its composition root (its pack root, say) -- a domain's own code is never
loaded through its own entry point. `pin` is the domain's plugin pin, read by the domain and passed
in: None = every installed entry point; "" = none; "a,b" = exactly those (a built-in's name is a
valid pin entry, so a pin written before a plugin became a built-in still loads).

`ContentPluginError` IS `platform_kit.plugins.PluginLoadError` (an ImportError): the process could
not import what it was pinned to run. Every failure surfaces at the first `discover()` -- the
loader's boot read -- so a broken plugin is a crashed boot, never a source quietly dropped.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from typing import Any

import pluggy
from pydantic import BaseModel

from content_data.registry import hookspecs, kinds
from content_data.registry.hookspecs import PROJECT
from platform_kit import plugins as _ep
from platform_kit.registry import Registry

#: The core's own built-in plugin, registered first by every discover(): the built-in kinds.
CORE_BUILTINS: tuple[tuple[str, object], ...] = ((kinds.__name__, kinds),)
_KIND_RX = r"^[a-z][a-z0-9_]*$"

ContentPluginError = _ep.PluginLoadError


@dataclass(frozen=True)
class SourceKind:
    """One registered kind: its `content.yaml` name, the model its `attributes:` must satisfy, the
    lane transport it declares, its offline `normalize(raw, *, source_id, data_class) -> ContentItem`
    (None = the kind cannot be checked offline: a finding), and the plugin that registered it --
    filled by discover(), so a hook never claims another plugin's name."""

    name: str
    attributes: type[BaseModel]
    transport: str
    normalize: Callable[..., Any] | None = None
    plugin: str = ""


@dataclass(frozen=True)
class Plugins:
    """What the plugins contributed: kinds by name, pack roots in registration order, plugin names."""

    kinds: dict[str, SourceKind]
    pack_roots: tuple[Path, ...]
    names: tuple[str, ...]


def installed() -> frozenset[str]:
    """Every installed `content_data` entry-point NAME, whatever the pin narrows."""
    return frozenset(ep.name for ep in metadata.entry_points(group=PROJECT))


def _kind(plugin: str, k: SourceKind) -> SourceKind:
    def refuse(why: str) -> ContentPluginError:
        return ContentPluginError(PROJECT, plugin, "register", f"kind {k.name!r} {why}")

    if not re.match(_KIND_RX, k.name):
        raise refuse("must be snake_case")
    if not (isinstance(k.attributes, type) and issubclass(k.attributes, BaseModel)):
        raise refuse("attributes must be a pydantic model")
    if k.attributes.model_config.get("extra") != "forbid":
        raise refuse(f"attributes model {k.attributes.__name__} must set extra='forbid' -- a typo'd key is a finding")
    return dataclasses.replace(k, plugin=plugin)


def _root(plugin: str, root: object) -> Path:
    p = Path(str(root)).resolve()
    if not p.is_dir():
        raise ContentPluginError(PROJECT, plugin, "register", f"pack root {p} is not a directory")
    return p


def discover(
    pin: str | None = None,
    *,
    builtins: Sequence[tuple[str, object]] = (),
    extra: Iterable[tuple[str, object]] = (),
    entry_points: Callable[[], Iterable[Any]] | None = None,
) -> Plugins:
    """Load CORE_BUILTINS, the caller's `builtins`, `extra` (in-process plugins: tests), then the
    pinned entry points; collect every kind and pack root. Raises ContentPluginError on any load
    failure, refusal or collision."""
    pm = pluggy.PluginManager(PROJECT)
    loaded = _ep.load(
        pm,
        group=PROJECT,
        hookspecs=hookspecs,
        pin=pin,
        entry_points=entry_points,
        builtins=[*CORE_BUILTINS, *builtins, *extra],
    )
    kinds_by: dict[str, SourceKind] = {}
    roots: dict[Path, str] = {}
    for name in loaded.plugins:  # R10: load order, one plugin per collect so every kind is attributed
        one = _ep.Loaded(loaded.group, (name,), loaded.origin)
        got_kinds: Registry[SourceKind] = Registry("source kind", key=lambda k: k.name)
        _ep.collect(pm, "register_sources", got_kinds, loaded=one, kind=SourceKind)
        for k in got_kinds.values():
            if k.name in kinds_by:
                raise ContentPluginError(
                    PROJECT,
                    name,
                    "duplicate",
                    f"kind {k.name!r} registered by both {kinds_by[k.name].plugin!r} and {name!r}",
                )
            kinds_by[k.name] = _kind(name, k)
        got_roots: Registry[object] = Registry("pack root", key=lambda r: str(Path(str(r)).resolve()))
        _ep.collect(pm, "register_packs", got_roots, loaded=one)
        for r in got_roots.values():
            p = _root(name, r)
            if p in roots:
                raise ContentPluginError(
                    PROJECT, name, "duplicate", f"pack root {p} registered by both {roots[p]!r} and {name!r}"
                )
            roots[p] = name
    return Plugins(kinds=kinds_by, pack_roots=tuple(roots), names=loaded.plugins)
