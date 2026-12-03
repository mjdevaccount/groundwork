"""Collect the content registry's kinds and prompt-pack roots -- built-ins and the pack path, LOUDLY.

Nothing here discovers. Two sources feed one `Plugins`:

  * BUILT-INS, in-process: the core's own kinds (`kinds.builtin_kinds()`, always first, under the
    name `CORE`), then the caller's `builtins`, `(name, contributions)` pairs in the order given,
    where each contribution is a `SourceKind` or a `PromptPacks`. A domain passes its own at its
    composition root.
  * THE PACK PATH (content contract): a pack contributes a `SourceKind` as kind
    `content_source_kind` and a `PromptPacks` as kind `content_prompt_packs` through pack-contracts'
    one hook; the host loads its packs with platform-kit `packs` and hands the REPORT to
    `discover(pack_report=)`, which holds it with `content_data.contract.check` (an unknown
    `content_*` kind, an unpinned pack and a wrong shape are refused there, as ContentRegistryError).

Both land under the same checks:

  * a KIND is a `SourceKind`: snake_case name, a pydantic attributes model with `extra="forbid"`,
    attributed to the built-in or the pack that contributed it;
  * a PACK ROOT is a directory that exists;
  * a kind or pack root contributed twice RAISES naming both (`stage="duplicate"`).

`ContentPluginError` IS `platform_kit.plugins.PluginLoadError` (an ImportError, group `PROJECT`):
every failure surfaces at the first `discover()` -- the loader's boot read -- so a broken
contribution is a crashed boot, never a source quietly dropped.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from pydantic import BaseModel

from content_data.golden import Golden
from content_data.registry import kinds
from platform_kit import plugins as _ep

if TYPE_CHECKING:
    from content_data.contract import PackReport

#: The group every ContentPluginError names.
PROJECT = "content_data"
#: The name the core's built-in kinds are attributed to (always the first entry of `Plugins.names`).
CORE = kinds.__name__
_KIND_RX = r"^[a-z][a-z0-9_]*$"
#: the content-contract kinds a pack registers a source kind and a pack root under
SOURCE_KIND = "content_source_kind"
PROMPT_PACKS = "content_prompt_packs"

ContentPluginError = _ep.PluginLoadError


@dataclass(frozen=True)
class SourceKind:
    """One registered kind: its `content.yaml` name, the model its `attributes:` must satisfy, the
    lane transport it declares, its offline `normalize(raw, *, source_id, data_class) -> ContentItem`
    (None = the kind cannot be checked offline: a finding), and the built-in or pack that
    contributed it -- filled by discover(), so a contribution never claims another's name."""

    name: str
    attributes: type[BaseModel]
    transport: str
    normalize: Callable[..., Any] | None = None
    plugin: str = ""
    #: the contribution kind, so a SourceKind is a pack-contracts Contribution as it stands
    kind: str = SOURCE_KIND


@dataclass(frozen=True)
class PromptPacks:
    """A directory of prompt packs (kind `content_prompt_packs`): `name` is its key in the pack's
    manifest, `root` holds `<feature.action>/pack.yaml` (llm-ports' frozen-sha packs). `golden`
    (content 1.4) is the golden harness's hand-off per pack id (`content_data.golden.Golden`);
    None = the manifests say it all."""

    name: str
    root: Path
    kind: str = PROMPT_PACKS
    golden: Mapping[str, Golden] | None = None


@dataclass(frozen=True)
class Plugins:
    """What was contributed: kinds by name, pack roots in contribution order, built-in names."""

    kinds: dict[str, SourceKind]
    pack_roots: tuple[Path, ...]
    names: tuple[str, ...]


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


def _add_kind(kinds_by: dict[str, SourceKind], k: SourceKind) -> None:
    if k.name in kinds_by:
        why = f"kind {k.name!r} registered by both {kinds_by[k.name].plugin!r} and {k.plugin!r}"
        raise ContentPluginError(PROJECT, k.plugin, "duplicate", why)
    kinds_by[k.name] = k


def _add_root(roots: dict[Path, str], p: Path, who: str) -> None:
    if p in roots:
        raise ContentPluginError(
            PROJECT, who, "duplicate", f"pack root {p} registered by both {roots[p]!r} and {who!r}"
        )
    roots[p] = who


def _from_builtin(name: str, contributions: object, kinds_by: dict[str, SourceKind], roots: dict[Path, str]) -> None:
    """One built-in's contributions, checked, attributed to `name`."""
    if not isinstance(contributions, Iterable) or isinstance(contributions, (str, bytes)):
        raise ContentPluginError(
            PROJECT, name, "register", f"a built-in is an iterable of contributions, got {type(contributions).__name__}"
        )
    for thing in contributions:
        if isinstance(thing, SourceKind):
            _add_kind(kinds_by, checked_kind(name, thing))
        elif isinstance(thing, PromptPacks):
            if thing.golden is not None:  # Plugins keeps roots only: golden would be dropped
                raise ContentPluginError(
                    PROJECT, name, "register", f"prompt packs {thing.name!r}: golden arrives by the pack path only"
                )
            _add_root(roots, checked_root(name, thing.root), name)
        else:
            raise ContentPluginError(
                PROJECT, name, "register", f"contributed {type(thing).__name__}, not a SourceKind or PromptPacks"
            )


def _from_packs(
    held: Mapping[str, Mapping[str, object]],
    owner: Mapping[tuple[str, str], str],
    kinds_by: dict[str, SourceKind],
    roots: dict[Path, str],
) -> None:
    """The pack path: `contract.check`'s held source kinds and prompt-pack roots (already checked,
    a kind attributed to its pack), under the built-ins' duplicate refusal."""
    for thing in held.get(SOURCE_KIND, {}).values():
        _add_kind(kinds_by, cast("SourceKind", thing))  # check() held every content_source_kind to SourceKind
    for name, thing in held.get(PROMPT_PACKS, {}).items():
        p = Path(cast("PromptPacks", thing).root).resolve()  # check() held it to PromptPacks
        _add_root(roots, p, owner[(PROMPT_PACKS, name)])


def discover(
    *,
    builtins: Sequence[tuple[str, object]] = (),
    pack_report: PackReport | None = None,
) -> Plugins:
    """Collect the core's kinds, then each of `builtins` (`(name, contributions)` in order), then the
    PACK path (`pack_report`, a `platform_kit.packs` report, held by `content_data.contract.check`).
    Raises ContentPluginError on a refused or duplicate contribution or two built-ins with one name,
    ContentRegistryError on a contribution the contract refuses."""
    kinds_by: dict[str, SourceKind] = {}
    roots: dict[Path, str] = {}
    names: list[str] = []
    for name, contributions in ((CORE, kinds.builtin_kinds()), *builtins):
        if name in names:
            raise ContentPluginError(PROJECT, name, "duplicate", f"two built-ins are named {name!r}")
        _from_builtin(name, contributions, kinds_by, roots)
        names.append(name)
    if pack_report is not None:
        from content_data import contract  # contract imports this module: a local import

        _from_packs(contract.check(pack_report), pack_report.owner, kinds_by, roots)
    return Plugins(kinds=kinds_by, pack_roots=tuple(roots), names=tuple(names))
