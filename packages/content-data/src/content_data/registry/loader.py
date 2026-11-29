"""Load a `content.yaml` -- a domain's content sources as DATA -- into lane specs, or fail.

    read(path)            the YAML as plain data: a mapping, no anchors/aliases, a known
                          `schema_version` (checked first, with its own message)
    load(path, ...)       discover plugins, build the kind union over the domain's model, validate,
                          resolve every pack ref, and build one lane spec per entry -> `Loaded`

DOMAIN-NEUTRAL. The loader knows no domain: the caller passes, at its composition root, the file,
the domain's source model (`base`, a model.SourceBase subclass), the lane spec class it builds
(`spec`, called with the entry's `spec_fields()`), its own built-in plugins and its plugin pin.
Registering the specs into a registry is the domain's too.

A REGISTRY LOAD FAILURE FAILS BOOT. Every defect -- unreadable
file, unknown version, an unknown kind, a typo'd key, a template marker, a pack ref that does not
resolve, a spec the lane rules refuse, a plugin that will not load -- raises ContentRegistryError
naming the file and the defect. Nothing is skipped: a source dropped quietly is a lane nobody
ingests and nobody pages on.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml
from pydantic import ValidationError

from content_data.registry import packs as _packs
from content_data.registry import plugins as _plugins
from content_data.registry.model import SUPPORTED_VERSIONS, SourceBase, build

if TYPE_CHECKING:
    from content_data.contract import PackReport


class ContentRegistryError(RuntimeError):
    """content.yaml (or a plugin or pack it names) cannot be loaded. Fails boot."""


@dataclass(frozen=True)
class Loaded:
    path: Path
    plugins: _plugins.Plugins
    entries: tuple[SourceBase, ...]
    specs: tuple[Any, ...]
    packs: dict[str, _packs.ContentPack]

    def entry(self, source_id: str) -> SourceBase:
        return next(e for e in self.entries if e.id == source_id)


def read(path: Path) -> dict[str, Any]:
    """The file as data. Refuses an alias (a YAML reference is a second way to say a value -- a
    language), a non-mapping, and an unknown schema_version before any model runs."""
    try:
        text = path.read_text(encoding="utf-8")
        events = list(yaml.parse(text, Loader=yaml.SafeLoader))
        raw = yaml.safe_load(text)
    except (OSError, yaml.YAMLError) as exc:
        raise ContentRegistryError(f"{path.name}: unreadable: {type(exc).__name__}: {exc}") from exc
    if any(isinstance(e, yaml.AliasEvent) or getattr(e, "anchor", None) for e in events):
        raise ContentRegistryError(
            f"{path.name}: YAML anchors/aliases are refused -- write each value out "
            "(content.yaml is data, never a language)"
        )
    if not isinstance(raw, dict):
        raise ContentRegistryError(f"{path.name}: the top level must be a mapping")
    version = raw.get("schema_version")
    if version not in SUPPORTED_VERSIONS:
        raise ContentRegistryError(
            f"{path.name}: schema_version {version!r} is not one this code reads "
            f"{SUPPORTED_VERSIONS} -- refusing to guess at an unknown shape"
        )
    return raw


def _spec(entry: SourceBase, kind: _plugins.SourceKind, spec: Callable[..., Any]) -> Any:
    attrs: Any = getattr(entry, "attributes", None)
    return spec(
        kind="content",
        transport=kind.transport,
        **entry.spec_fields(),
        **(attrs.spec_fields() if attrs is not None else {}),
    )


def _all_errors(exc: ValidationError) -> str:
    """EVERY validation error, one per line -- a fix-one-rerun-find-the-next loop is how a 19-source
    file gets edited badly: report them all."""
    errs = exc.errors()
    lines = [f"  {'.'.join(str(p) for p in e['loc']) or '<root>'}: {e['msg']}" for e in errs]
    return f"{len(errs)} error(s):\n" + "\n".join(lines)


def load(
    path: Path,
    *,
    base: type[SourceBase],
    spec: Callable[..., Any],
    pin: str | None = None,
    builtins: Sequence[tuple[str, object]] = (),
    plugins: _plugins.Plugins | None = None,
    extra_plugins: Iterable[tuple[str, object]] = (),
    pack_report: PackReport | None = None,
) -> Loaded:
    """Validate the whole file against `base` and build every `spec`. `pin` and `builtins` are the
    domain's, `pack_report` its pack report (plugins.discover). `plugins` (an already-discovered
    set) and `pack_report` exclude each other: the report would go unchecked. Raises
    ContentRegistryError on ANY defect."""
    if plugins is not None and pack_report is not None:
        raise ContentRegistryError(
            f"{path.name}: pass plugins= or pack_report=, not both (an already-discovered set skips the report)"
        )
    try:
        found = plugins or _plugins.discover(pin, builtins=builtins, extra=extra_plugins, pack_report=pack_report)
    except _plugins.ContentPluginError as exc:
        raise ContentRegistryError(f"{path.name}: {exc}") from exc
    raw = read(path)
    try:
        cfg = build(found.kinds, base=base).model_validate(raw)
    except ValidationError as exc:
        raise ContentRegistryError(f"{path.name}: {_all_errors(exc)}") from exc
    entries: tuple[SourceBase, ...] = tuple(cfg.sources)  # type: ignore[attr-defined]
    loaded_packs: dict[str, _packs.ContentPack] = {}
    specs: list[Any] = []
    errors: list[str] = []  # every pack/lane refusal, all at once -- never the first and a rerun
    for e in entries:
        for ref in e.packs:
            if ref not in loaded_packs:
                try:
                    loaded_packs[ref] = _packs.load(ref, found.pack_roots)
                except _packs.ContentPackInvalid as exc:
                    errors.append(f"  source {e.id!r}: {exc}")
        try:
            specs.append(_spec(e, found.kinds[e.kind], spec))
        except ValueError as exc:  # the lane rules (the spec's __post_init__) refused it
            errors.append(f"  source {e.id!r}: {exc}")
    if errors:
        raise ContentRegistryError(f"{path.name}: {len(errors)} error(s):\n" + "\n".join(errors))
    return Loaded(path=path, plugins=found, entries=entries, specs=tuple(specs), packs=loaded_packs)
