"""Content configurations a PACK contributes: the content registry as a thin caller of the pack loader.

A pack (groundwork pack-contracts) declares `content_config = ["<name>"]` under its manifest's
`provides` and registers one contribution of kind `content_config`: the ARGUMENTS `loader.load`
takes -- the file, the domain's source model, its built-in content plugins. The HOST loads packs once,
at boot, with `platform_kit.packs.load_packs` and hands this module the REPORT (its pins are
read: a pack that does not pin `content` is refused). Nothing here loads anything: one loader per
process (the packs are the host's call), and this package does not import the pack loader, so a
domain that runs no packs pays nothing.

    found = configs(report)                        # {name: ContentConfig}, every one checked (contract.check)
    cfg = select(report, "flavour")                # exactly one (name None = the only one)
    loaded = load_config(cfg, spec=SourceSpec, pin=content_plugins_pin, pack_report=report)

A contribution of kind `content_config` that does not conform raises ContentRegistryError naming
it, as does a selection that finds none or more than one: a content flavour that silently did not
arrive is a registry nobody notices is empty.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, cast, runtime_checkable

from content_data.registry import loader as _loader
from content_data.registry import plugins as _plugins
from content_data.registry.loader import ContentRegistryError
from content_data.registry.model import SourceBase

if TYPE_CHECKING:
    from content_data.contract import PackReport

#: The contribution kind a pack's manifest `provides` for a content configuration.
KIND = "content_config"


@runtime_checkable
class ContentConfig(Protocol):
    """What a `content_config` contribution carries; a frozen dataclass with these fields conforms."""

    @property
    def kind(self) -> str: ...
    @property
    def name(self) -> str: ...
    @property
    def content_yaml(self) -> Path: ...
    @property
    def source_model(self) -> type[SourceBase]: ...
    @property
    def builtins(self) -> Sequence[tuple[str, object]]: ...


_FIELDS = ("kind", "name", "content_yaml", "source_model", "builtins")


def checked(key: tuple[str, str], thing: object, pack: str | None = None) -> ContentConfig:
    """`thing` (contributed under `key`, by `pack`) as a ContentConfig, refusing as
    ContentRegistryError every shape `load_config` could not load: a contribution `select()` hands
    out must load or fail in the loader's own typed error, never a raw TypeError."""
    who = f" (pack {pack!r})" if pack is not None else ""

    def refuse(why: str) -> ContentRegistryError:
        return ContentRegistryError(f"content_config {key[1]!r}{who}: {why}")

    if not isinstance(thing, ContentConfig):
        missing = [f for f in _FIELDS if not hasattr(thing, f)]
        raise refuse(f"{type(thing).__name__} lacks {missing} of the ContentConfig protocol")
    if not isinstance(thing.content_yaml, (str, os.PathLike)):
        raise refuse(f"content_yaml must be a path, got {type(thing.content_yaml).__name__}")
    if not Path(thing.content_yaml).is_file():
        raise refuse(f"content_yaml {thing.content_yaml} is not a file")
    if not (isinstance(thing.source_model, type) and issubclass(thing.source_model, SourceBase)):
        raise refuse("source_model must be a model.SourceBase subclass")
    b = thing.builtins
    if not (
        isinstance(b, (tuple, list)) and all(isinstance(e, tuple) and len(e) == 2 and isinstance(e[0], str) for e in b)
    ):
        raise refuse("builtins must be a sequence of (name, plugin) pairs")
    return thing


def _from(source: PackReport | Mapping[tuple[str, str], object]) -> dict[str, ContentConfig]:
    from content_data import contract  # contract imports this module: a local import

    if isinstance(source, contract.PackReport):  # every pack's pin read, every content_* kind held
        return {name: cast("ContentConfig", c) for name, c in contract.check(source).get(KIND, {}).items()}
    return {
        key[1]: checked(key, thing) for key, thing in sorted(source.items(), key=lambda kv: kv[0]) if key[0] == KIND
    }


def configs(source: PackReport | Mapping[tuple[str, str], object]) -> dict[str, ContentConfig]:
    """Every `content_config` contribution, by name, each checked. `source` is a pack REPORT
    (`platform_kit.packs.Packs`): held by `content_data.contract.check`, so a pack that does not
    pin `content` is refused. A bare mapping is a host's OWN in-process configurations, never a
    pack's: it has no pins to read."""
    return _from(source)


def select(source: PackReport | Mapping[tuple[str, str], object], name: str | None = None) -> ContentConfig:
    """The one content configuration the host runs: `name`'s, or the only one when name is None.
    `source` as `configs` takes it."""
    found = _from(source)
    if name is not None:
        if name not in found:
            raise ContentRegistryError(f"no pack contributes content_config {name!r} (contributed: {sorted(found)})")
        return found[name]
    if len(found) != 1:
        raise ContentRegistryError(f"expected exactly one content_config contribution, got {sorted(found)}")
    return next(iter(found.values()))


def load_config(
    config: ContentConfig,
    *,
    spec: Callable[..., Any],
    pin: str | None = None,
    path: Path | None = None,
    plugins: _plugins.Plugins | None = None,
    extra_plugins: Iterable[tuple[str, object]] = (),
    pack_report: PackReport | None = None,
) -> _loader.Loaded:
    """`loader.load` over a contributed configuration (`path` overrides its file; `plugins` is an
    already-discovered set, as `loader.load` takes). Raises ContentRegistryError on any defect."""
    return _loader.load(
        path or Path(config.content_yaml),
        base=config.source_model,
        spec=spec,
        pin=pin,
        builtins=tuple(config.builtins),
        plugins=plugins,
        extra_plugins=extra_plugins,
        pack_report=pack_report,
    )


__all__ = ["KIND", "ContentConfig", "ContentRegistryError", "checked", "configs", "load_config", "select"]
