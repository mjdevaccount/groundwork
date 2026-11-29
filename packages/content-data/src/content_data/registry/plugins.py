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

THE PACK PATH, AND THE SHIM (content contract 1.0). A source kind and a pack root are now
contribution KINDS of the content contract (`content_data.contract`): a pack registers a
`SourceKind` as kind `content_source_kind` and a `PromptPacks` as kind `content_prompt_packs`
through pack-contracts' one hook, and the host hands the pack REPORT to `discover(pack_report=)`, which
holds it with `content_data.contract.check` (an unknown `content_*` kind, an unpinned pack and a
wrong shape are refused there, as ContentRegistryError). Both paths land in ONE `Plugins`, under
the same checks and the same duplicate refusal, so a kind moved from a hook to a pack is the same
kind. The two `content_data`
hooks are DEPRECATED and still work. 0.5.0 warns nobody: a warning before any host has moved
would fail every consumer suite that runs `-W error`, and the strangler moves one host at a time.
Instead `Plugins.via_hooks` names every plugin (but the core's own built-in) that still registered
through a hook -- the adoption telemetry a host logs at boot. The runtime DeprecationWarning
arrives in the minor after the hosts have moved; the `content_data` pluggy project is removed at
content-data 1.0.0.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pluggy
from pydantic import BaseModel

from content_data.golden import Golden
from content_data.registry import hookspecs, kinds
from content_data.registry.hookspecs import PROJECT
from platform_kit import plugins as _ep
from platform_kit.registry import Registry

if TYPE_CHECKING:
    from content_data.contract import PackReport

#: The core's own built-in plugin, registered first by every discover(): the built-in kinds.
CORE_BUILTINS: tuple[tuple[str, object], ...] = ((kinds.__name__, kinds),)
_KIND_RX = r"^[a-z][a-z0-9_]*$"
#: the content-contract kinds a pack registers a source kind and a pack root under
SOURCE_KIND = "content_source_kind"
PROMPT_PACKS = "content_prompt_packs"

ContentPluginError = _ep.PluginLoadError
_CORE_NAMES = frozenset(name for name, _ in CORE_BUILTINS)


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
    #: the contribution kind, so a SourceKind is a pack-contracts Contribution as it stands
    kind: str = SOURCE_KIND


@dataclass(frozen=True)
class PromptPacks:
    """A directory of prompt packs a pack contributes (kind `content_prompt_packs`): `name` is its
    key in the pack's manifest, `root` holds `<feature.action>/pack.yaml` (llm-ports' frozen-sha
    packs). Replaces the deprecated `register_packs` hook. `golden` (content 1.4) is the golden
    harness's hand-off per pack id (`content_data.golden.Golden`); None = the manifests say it all."""

    name: str
    root: Path
    kind: str = PROMPT_PACKS
    golden: Mapping[str, Golden] | None = None


@dataclass(frozen=True)
class Plugins:
    """What the plugins contributed: kinds by name, pack roots in registration order, plugin names."""

    kinds: dict[str, SourceKind]
    pack_roots: tuple[Path, ...]
    names: tuple[str, ...]
    #: plugins (not the core's built-in) that registered through the DEPRECATED hooks, in load order;
    #: empty once every contribution comes by the pack path
    via_hooks: tuple[str, ...] = ()


def installed() -> frozenset[str]:
    """Every installed `content_data` entry-point NAME, whatever the pin narrows."""
    return frozenset(ep.name for ep in metadata.entry_points(group=PROJECT))


def checked_kind(plugin: str, k: SourceKind) -> SourceKind:
    """`k` held to a kind's rules (snake_case name, a pydantic attributes model with
    `extra="forbid"`) and attributed to `plugin`. Raises ContentPluginError naming it."""

    def refuse(why: str) -> ContentPluginError:
        return ContentPluginError(PROJECT, plugin, "register", f"kind {k.name!r} {why}")

    if not re.match(_KIND_RX, k.name):
        raise refuse("must be snake_case")
    if not (isinstance(k.attributes, type) and issubclass(k.attributes, BaseModel)):
        raise refuse("attributes must be a pydantic model")
    if k.attributes.model_config.get("extra") != "forbid":
        raise refuse(f"attributes model {k.attributes.__name__} must set extra='forbid' -- a typo'd key is a finding")
    return dataclasses.replace(k, plugin=plugin)


def checked_root(plugin: str, root: object) -> Path:
    """`root` resolved, when it is a directory. Raises ContentPluginError naming `plugin`."""
    p = Path(str(root)).resolve()
    if not p.is_dir():
        raise ContentPluginError(PROJECT, plugin, "register", f"pack root {p} is not a directory")
    return p


def _from_packs(
    held: Mapping[str, Mapping[str, object]],
    owner: Mapping[tuple[str, str], str],
    kinds_by: dict[str, SourceKind],
    roots: dict[Path, str],
) -> None:
    """The pack path: `contract.check`'s held source kinds and prompt-pack roots (already checked,
    a kind attributed to its pack), under the hook path's duplicate refusal."""
    for thing in held.get(SOURCE_KIND, {}).values():
        k = cast("SourceKind", thing)  # check() held every content_source_kind to SourceKind
        if k.name in kinds_by:
            why = f"kind {k.name!r} registered by both {kinds_by[k.name].plugin!r} and {k.plugin!r}"
            raise ContentPluginError(PROJECT, k.plugin, "duplicate", why)
        kinds_by[k.name] = k
    for name, thing in held.get(PROMPT_PACKS, {}).items():
        who = owner[(PROMPT_PACKS, name)]
        p = Path(cast("PromptPacks", thing).root).resolve()  # check() held it to PromptPacks
        if p in roots:
            raise ContentPluginError(
                PROJECT, who, "duplicate", f"pack root {p} registered by both {roots[p]!r} and {who!r}"
            )
        roots[p] = who


def discover(
    pin: str | None = None,
    *,
    builtins: Sequence[tuple[str, object]] = (),
    extra: Iterable[tuple[str, object]] = (),
    entry_points: Callable[[], Iterable[Any]] | None = None,
    pack_report: PackReport | None = None,
) -> Plugins:
    """Load CORE_BUILTINS, the caller's `builtins`, `extra` (in-process plugins: tests), then the
    pinned entry points; collect every kind and pack root; then the PACK path (`pack_report`, a
    `platform_kit.packs` report, held by `content_data.contract.check`). Raises ContentPluginError
    on any load failure, hook refusal or collision, ContentRegistryError on a contribution the
    contract refuses. A plugin but the core's built-in that registered through a hook
    is named in `via_hooks` (the pack path replaces the hooks)."""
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
    via_hooks: list[str] = []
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
            kinds_by[k.name] = checked_kind(name, k)
        got_roots: Registry[object] = Registry("pack root", key=lambda r: str(Path(str(r)).resolve()))
        _ep.collect(pm, "register_packs", got_roots, loaded=one)
        for r in got_roots.values():
            p = checked_root(name, r)
            if p in roots:
                raise ContentPluginError(
                    PROJECT, name, "duplicate", f"pack root {p} registered by both {roots[p]!r} and {name!r}"
                )
            roots[p] = name
        if (got_kinds or got_roots) and name not in _CORE_NAMES:
            via_hooks.append(name)
    if pack_report is not None:
        from content_data import contract  # contract imports this module: a local import

        _from_packs(contract.check(pack_report), pack_report.owner, kinds_by, roots)
    return Plugins(kinds=kinds_by, pack_roots=tuple(roots), names=loaded.plugins, via_hooks=tuple(via_hooks))
