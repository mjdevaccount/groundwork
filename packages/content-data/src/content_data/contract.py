"""The CONTENT contract: one contract every content pack follows, however deep it goes.

A content pack is a pack-contracts pack (manifest + plugin, one hook) that pins this contract in its
manifest, `contracts = {content = "1.0"}`, and contributes through pack-contracts' one hook. Each
capability is a contribution KIND: a slug, the Protocol or frozen value type a contribution of that
kind must be, and the content-contract version that added it. A pack's DEPTH is the set of kinds
it provides; a shallow pack provides a few, a deep one more. A kind a pack uses but another provides
is a manifest `needs`, as for any pack-contracts key.

    report = load_packs(pin=pin, contracts=SPEAKS)   # the host speaks this contract
    found = check(report)                            # every content_* contribution, held to its kind
    cfg = select(report, "flavour")                 # configs.select: check(report), then one config
    loaded = load_config(cfg, spec=Spec, pack_report=report)   # the pack path runs check() itself

Kinds in 1.0 (each already has a producer and a consumer; a kind enters the contract in the MINOR
whose adoption step first uses it, never as a guess frozen in a ledger):

    content_config         `registry.configs.ContentConfig`: the domain's content.yaml, model, built-ins
                           (since content-data 1.0.0 a built-in is `(name, contributions)`, not a
                           pluggy plugin object: the release that dropped the hooks)
    content_source_kind    `registry.plugins.SourceKind`: a `kind:` content.yaml may name (was a hook)
    content_prompt_packs   `registry.plugins.PromptPacks`: a prompt-pack root (was a hook)

Added in 1.1 (strangler step S1, the first live capability):

    content_claim_producer `claims.ClaimProducer`: a reader of dated, gradeable claims; the host
                           writes its drafts with `claims.write_claims`

Added in 1.2 (strangler step S2, grading):

    content_claim_resolver `resolvers.ClaimResolver`: a settler of stored claims past their
                           horizon, one per (route, kind); the host dispatches with
                           `resolvers.resolve_with` and writes the `Resolved`. `check` refuses two
                           resolvers that settle one (route, kind), whichever packs they come from

Added in 1.3 (strangler step S4, entities):

    content_entity_resolver `entities.EntityResolver`: a placer of mentions on one axis (a pure
                           decision, its context read by the host); the host dispatches with
                           `entities.resolve_entity` and counts each refusal by its declared
                           reason. `check` refuses two resolvers on one axis, across packs

Added in 1.4 (strangler step S5a, the golden hand-off), no new kind:

    content_prompt_packs   gains `golden` (pack id -> `golden.Golden`: output, prepare, extra,
                           role), a DEFAULTED field appended, so a 1.0 pack's contribution still
                           holds. The host's harness reads it with `golden.golden_index`. `check`
                           refuses an entry naming a pack the root does not ship, and one pack id
                           with entries from two contributions, across packs

Added in 1.5 (strangler step S5b, work-market producers):

    content_market_actions `market.MarketActions`: a pluggy plugin whose `market_actions()` hook
                           returns the pack's llm-ports action registry; the host hands every one
                           to its dispatcher with `market.market_builtins`. `check` refuses a
                           module with no callable hook, and one module contributed twice

Added in 1.6 (strangler step S5c-1, the grounding counter), no new kind:

    content_claim_producer gains `abstains` (the abstention names its counts may carry), a
                           DEFAULTED field appended. `claims.write_claims` splits the declared
                           counts out as `ClaimRun.abstained` and marks a run degraded when a count
                           key says abstain but is not declared. `check` refuses a name that is
                           not an abstention name (`claims.valid_abstain`) and a name declared twice

Added in 1.7 (strangler step S3b, learning loops):

    content_learning_loop  `loops.LoopSpec`: one learning loop declared as data, five stage slots
                           (`loops.Slot`) naming what implements each and what the probe counts;
                           the host joins every one into its loop registry. `check` refuses a
                           spec whose id is not its key's name, a slot that is not a Slot and an
                           empty title; one id from two packs is the loader's refusal

Added in 1.8 (strangler step S6 prep, C7 "generics first": publisher as data):

    content_publisher      `publishers.Publisher`: who a pack publishes AS -- its voice prefix,
                           the prompt-pack contribution it runs (with per-publisher overrides),
                           its branding strings and, from ingest on, its source kind. `check`
                           refuses one whose name is not its key's name, a prompt root that is no
                           prompt-pack contribution, an override the root does not ship, two
                           colliding voice prefixes and a binding to an undeclared source kind

Added in 1.9 (strangler step S6, a pack's detectors as data):

    content_probe          `platform_kit.watch.spec.WatchdogSpec` (re-exported by `probes`): one
                           absence detector the pack owns; the host registers every one in its
                           watch registry beside its own, so the runner, dedup and pager are
                           shared. `check` refuses a spec whose id is not its key's name or not a
                           kebab-case slug, one with no description, and one with no callable
                           probe; the owner and `watches` kinds are the host's vocabulary

Added in 1.10, no new kind: content_probe's `WatchdogSpec` gains `kind` (defaulted, appended) and
a `name` property (= id), so a contributed spec IS a `pack_contracts` Contribution and crosses the
pack loader (1.9's spec had neither, and the loader refused every one). A probe sets
`kind="content_probe"`; `check` refuses any other kind

Added in 1.11 (strangler step S7, retrieval corpora as data):

    content_rag_corpus     `rag.corpus.RagCorpus`: the store source tags a pack's corpus owns, its
                           display label and the embedding space it is served from; the host scopes
                           a search with `rag.corpus.sources_of`. `check` refuses one whose name is
                           not its key's name, no or malformed source tags, no label, and one
                           source tag claimed by two corpora, across packs

Added in 1.12 (strangler step S8, item quality as data):

    content_item_filter    `filters.ItemFilter`: a pack's item-quality rule over the sources it
                           names -- a body `clean` and/or a `refuse(item, raw) -> reason` from a
                           closed set of declared reasons; `filters.apply` runs them, and the
                           conformance kit runs `apply` over a domain's synthetic fixtures. `check`
                           refuses one whose name is not its key's name, no or malformed sources,
                           neither refuse nor clean, a non-callable rule, and a refuse with no
                           declared reasons

Added in 1.13 (strangler step S8, a second publisher's items are served):

    content_item_reader    `items.ItemReader`: a pack's read of its STORED items over the source
                           ids it names -- `items(source, *, subject, limit, ports)` returns
                           `ItemRow`s newest first; the host serves exactly the sources some reader
                           owns (`items.reader_for`). `check` refuses one whose name is not its
                           key's name, no or malformed sources, a non-callable read, and one
                           source claimed by two readers, across packs

VALUE TYPES A KIND HANDS OVER are contract too. A `ClaimProducer` returns a `ClaimBatch` of
`ClaimDraft`s holding `Evidence`: a field moved in any of them breaks every producer exactly as
one moved in the kind would, so the ledger records them under `values` (the same shape rule).
A `ClaimResolver` is handed a `DueClaim` and returns a `Resolved` (1.2). An `EntityResolver`
returns an `Entity` or a `Refused` (1.3). A `LoopSpec` holds `Slot`s (1.7). A probe returns a
`Probe` (1.9). An `ItemReader` returns `ItemRow`s (1.13).

NO TIER IN THE LEDGER (yet). The design names kinds both proofs need "core" and kinds only the deep
pack needs "optional"; the contract itself forces no pack to provide any kind (depth IS the set a
pack provides), and nothing reads a tier. A field nobody reads would be frozen into an append-only
ledger as a promise nobody keeps, so the tier enters in the minor that adds its first optional
kind AND the host-side reader that acts on it.

A PACK MUST PIN THIS CONTRACT to contribute its kinds. `check(report)` reads a pack report
(`platform_kit.packs.Packs`: contributions, owner, pins) and refuses a `content_*` contribution
from a pack whose manifest pins no `content` (the host's range check only sees pins a pack WROTE),
or whose pin is older than the kind (a pack pinning 1.0 cannot use a kind that arrived in 1.1).

VERSIONING: `CONTENT_CONTRACT` is `MAJOR.MINOR` on its own committed ledger (`contract-ledger.json`),
held by pack-contracts' rule (`pack_contracts.surface.verify_ledger` with this module's
`evolution_errors`). A MINOR only adds: a new kind (its `since` the new version), a DEFAULTED field
APPENDED to a value type. Everything else is a MAJOR: a kind removed, renamed or re-typed (its
class), a Protocol member added or changed (a runtime Protocol cannot hold an optional member, so
new depth inside a capability is a NEW kind), a field moved, re-typed or re-defaulted
(`content_data.contract_shape`). A pack's pin is a range (`1.2` = at least 1.2, below 2.0), checked
by the pack loader before any pack code runs.

`python -m content_data.contract surface` prints the live entry the ledger must end with.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Protocol, cast, runtime_checkable

from content_data import claims, entities, filters, golden, items, loops, market, probes, publishers, resolvers
from content_data.contract_shape import shape_errors, shape_surface
from content_data.rag import corpus
from content_data.registry import configs, plugins
from content_data.registry.loader import ContentRegistryError
from pack_contracts.contract import ContractVersion, satisfies
from pack_contracts.surface import load_ledger, verify_ledger

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

__all__ = [
    "CONTENT_CONTRACT",
    "CONTRACT_ID",
    "KINDS",
    "LEDGER_RESOURCE",
    "PREFIX",
    "SPEAKS",
    "VALUES",
    "Kind",
    "PackReport",
    "check",
    "evolution_errors",
    "ledger_errors",
    "live_surface",
    "main",
]

#: the contract's id: the key a pack's manifest pins it under, and the host's `contracts=` key
CONTRACT_ID = "content"
CONTENT_CONTRACT: ContractVersion = ContractVersion(1, 13)
#: what a host passes the pack loader to speak this contract (`load_packs(contracts=SPEAKS)`)
SPEAKS: Mapping[str, ContractVersion] = MappingProxyType({CONTRACT_ID: CONTENT_CONTRACT})
#: every kind of this contract starts with it; a `content_*` kind not in KINDS is refused
PREFIX = "content_"
LEDGER_RESOURCE = "contract-ledger.json"
Key = tuple[str, str]


@dataclass(frozen=True)
class Kind:
    """One capability: its slug, the version that added it, and the type a contribution of it must
    be (a runtime-checkable Protocol, or a frozen dataclass value type)."""

    name: str
    since: ContractVersion
    shape: type


KINDS: Mapping[str, Kind] = MappingProxyType(
    {
        k.name: k
        for k in (
            Kind(configs.KIND, ContractVersion(1, 0), configs.ContentConfig),
            Kind(plugins.SOURCE_KIND, ContractVersion(1, 0), plugins.SourceKind),
            Kind(plugins.PROMPT_PACKS, ContractVersion(1, 0), plugins.PromptPacks),
            Kind(claims.CLAIM_PRODUCER, ContractVersion(1, 1), claims.ClaimProducer),
            Kind(resolvers.CLAIM_RESOLVER, ContractVersion(1, 2), resolvers.ClaimResolver),
            Kind(entities.ENTITY_RESOLVER, ContractVersion(1, 3), entities.EntityResolver),
            Kind(market.MARKET_ACTIONS, ContractVersion(1, 5), market.MarketActions),
            Kind(loops.LEARNING_LOOP, ContractVersion(1, 7), loops.LoopSpec),
            Kind(publishers.PUBLISHER, ContractVersion(1, 8), publishers.Publisher),
            Kind(probes.PROBE, ContractVersion(1, 9), probes.WatchdogSpec),
            Kind(corpus.RAG_CORPUS, ContractVersion(1, 11), corpus.RagCorpus),
            Kind(filters.ITEM_FILTER, ContractVersion(1, 12), filters.ItemFilter),
            Kind(items.ITEM_READER, ContractVersion(1, 13), items.ItemReader),
        )
    }
)
#: the value types a kind hands over (a kind's return values), recorded like a kind's own shape
VALUES: tuple[type, ...] = (
    claims.ClaimBatch, claims.ClaimDraft, claims.Evidence, resolvers.DueClaim, resolvers.Resolved,
    entities.Entity, entities.Refused, golden.Golden, loops.Slot, probes.Probe, filters.FilterVerdict,
    items.ItemRow,
)  # fmt: skip


@runtime_checkable
class PackReport(Protocol):
    """What `check` reads of a pack report; `platform_kit.packs.Packs` (0.5.1+) conforms."""

    @property
    def contributions(self) -> Mapping[Key, object]: ...
    @property
    def owner(self) -> Mapping[Key, str]: ...
    @property
    def pins(self) -> Mapping[str, Mapping[str, ContractVersion]]: ...


def _refusal(key: Key, pack: str | None, why: str) -> ContentRegistryError:
    who = f" (pack {pack!r})" if pack is not None else ""
    return ContentRegistryError(f"{key[0]}/{key[1]}{who}: {why}")


def _held(key: Key, thing: object, pack: str) -> object:
    """One contribution held to its kind's type and checks, as a built-in is held."""
    kind, name = key
    if kind == configs.KIND:
        return configs.checked(key, thing, pack)  # the deep check: the file exists, the model is a SourceBase
    shape = KINDS[kind].shape
    if not isinstance(thing, shape):
        raise _refusal(key, pack, f"a {type(thing).__name__}, not a {shape.__name__}")
    try:
        if isinstance(thing, plugins.SourceKind):
            if thing.name != name:
                raise _refusal(key, pack, f"names kind {thing.name!r}")
            return plugins.checked_kind(pack, thing)
        # every kind whose type `thing` is gets its checks (a runtime Protocol may match more than one)
        for shape_type, held_by in _KIND_CHECKS:
            if isinstance(thing, shape_type):
                held_by(key, thing, pack)
    except plugins.ContentPluginError as exc:
        raise _refusal(key, pack, str(exc)) from exc
    return thing


def _check_prompt_packs(key: Key, thing: plugins.PromptPacks, pack: str) -> None:
    if not isinstance(thing.root, (str, os.PathLike)):
        raise _refusal(key, pack, f"root must be a path, got {type(thing.root).__name__}")
    if not Path(thing.root).is_absolute():  # resolved against the CWD, it would move with the process
        raise _refusal(key, pack, f"root {thing.root} is not absolute")
    plugins.checked_root(pack, thing.root)
    _check_golden(key, thing, pack)


def _check_golden(key: Key, p: plugins.PromptPacks, pack: str) -> None:
    """The golden hand-off holds its shape, and every entry names a pack the root ships."""
    errors = golden.golden_errors(p.golden)
    if not errors:
        errors = [f"golden names pack {pid!r}, which {p.root} does not ship"
                  for pid in (p.golden or {}) if not (Path(p.root) / pid / "pack.yaml").is_file()]  # fmt: skip
    if errors:
        raise _refusal(key, pack, "; ".join(errors))


def _golden_overlaps(found: Mapping[str, object], owner: Mapping[Key, str]) -> None:
    """One pack id with golden entries from two contributions is refused, across packs."""
    try:
        golden.golden_index(t for t in found.values() if isinstance(t, plugins.PromptPacks))
    except golden.GoldenOverlap as exc:
        packs = sorted({owner[(plugins.PROMPT_PACKS, n)] for n in found})
        raise ContentRegistryError(f"{plugins.PROMPT_PACKS} (packs {packs}): {exc}") from exc


def _check_market(key: Key, m: market.MarketActions, pack: str) -> None:
    if m.name != key[1]:
        raise _refusal(key, pack, f"names market actions {m.name!r}")
    errors = market.market_errors(m)
    if errors:
        raise _refusal(key, pack, "; ".join(errors))


def _check_loop(key: Key, spec: loops.LoopSpec, pack: str) -> None:
    if spec.id != key[1]:
        raise _refusal(key, pack, f"names loop {spec.id!r}")
    errors = loops.loop_errors(spec)
    if errors:
        raise _refusal(key, pack, "; ".join(errors))


def _check_publisher(key: Key, p: publishers.Publisher, pack: str) -> None:
    errors = [f"names publisher {p.name!r}"] if p.name != key[1] else publishers.publisher_errors(p)
    if errors:
        raise _refusal(key, pack, "; ".join(errors))


def _check_probe(key: Key, spec: probes.WatchdogSpec, pack: str) -> None:
    errors = [f"names probe {spec.id!r}"] if spec.id != key[1] else probes.probe_errors(spec)
    if errors:
        raise _refusal(key, pack, "; ".join(errors))


def _check_corpus(key: Key, c: corpus.RagCorpus, pack: str) -> None:
    errors = [f"names corpus {c.name!r}"] if c.name != key[1] else corpus.corpus_errors(c)
    if errors:
        raise _refusal(key, pack, "; ".join(errors))


def _check_filter(key: Key, f: filters.ItemFilter, pack: str) -> None:
    errors = [f"names filter {f.name!r}"] if f.name != key[1] else filters.filter_errors(f)
    if errors:
        raise _refusal(key, pack, "; ".join(errors))


def _check_reader(key: Key, r: items.ItemReader, pack: str) -> None:
    errors = [f"names reader {r.name!r}"] if r.name != key[1] else items.reader_errors(r)
    if errors:
        raise _refusal(key, pack, "; ".join(errors))


def _reader_overlaps(found: Mapping[str, object], owner: Mapping[Key, str]) -> None:
    """One source claimed by two item readers is refused, across packs."""
    errors = items.reader_errors_across(cast("items.ItemReader", t) for t in found.values())
    if errors:
        packs = sorted({owner[(items.ITEM_READER, n)] for n in found})
        raise ContentRegistryError(f"{items.ITEM_READER} (packs {packs}): " + "; ".join(errors))


def _corpus_overlaps(found: Mapping[str, object], owner: Mapping[Key, str]) -> None:
    """One store source tag claimed by two corpora is refused, across packs."""
    errors = corpus.corpus_errors_across(cast("corpus.RagCorpus", t) for t in found.values())
    if errors:
        packs = sorted({owner[(corpus.RAG_CORPUS, n)] for n in found})
        raise ContentRegistryError(f"{corpus.RAG_CORPUS} (packs {packs}): " + "; ".join(errors))


def _publisher_refs(out: Mapping[str, Mapping[str, object]], owner: Mapping[Key, str]) -> None:
    """Every publisher's references resolve and no two voice prefixes collide, across packs."""
    found = out.get(publishers.PUBLISHER, {})
    roots = {n: cast("plugins.PromptPacks", t).root for n, t in out.get(plugins.PROMPT_PACKS, {}).items()}
    errors = publishers.publisher_errors_across(
        (cast("publishers.Publisher", t) for t in found.values()), roots, out.get(plugins.SOURCE_KIND, {})
    )
    if errors:
        packs = sorted({owner[(publishers.PUBLISHER, n)] for n in found})
        raise ContentRegistryError(f"{publishers.PUBLISHER} (packs {packs}): " + "; ".join(errors))


def _market_overlaps(found: Mapping[str, object], owner: Mapping[Key, str]) -> None:
    """One plugin module contributed twice is refused, across packs."""
    try:
        market.market_builtins(found)
    except market.MarketOverlap as exc:
        packs = sorted({owner[(market.MARKET_ACTIONS, n)] for n in found})
        raise ContentRegistryError(f"{market.MARKET_ACTIONS} (packs {packs}): {exc}") from exc


def _check_producer(key: Key, p: claims.ClaimProducer, pack: str) -> None:
    if p.name != key[1]:
        raise _refusal(key, pack, f"names producer {p.name!r}")
    if not claims.valid_prefix(p.voice_prefix):
        raise _refusal(key, pack, f"voice_prefix {p.voice_prefix!r} is not dot-separated [a-z0-9-] slugs")
    if not p.kinds or not all(isinstance(k, str) and k for k in p.kinds):
        raise _refusal(key, pack, "declares no claim kinds")
    if not callable(p.claims):
        raise _refusal(key, pack, "claims is not callable")
    bad = sorted({a for a in p.abstains if not (isinstance(a, str) and claims.valid_abstain(a))}, key=repr)
    if bad:
        raise _refusal(key, pack, f"abstains {bad} are not abstention names (snake_case, `abstain` a part)")
    if len(set(p.abstains)) != len(p.abstains):
        raise _refusal(key, pack, "declares an abstention name twice")


def _check_resolver(key: Key, r: resolvers.ClaimResolver, pack: str) -> None:
    if r.name != key[1]:
        raise _refusal(key, pack, f"names resolver {r.name!r}")
    errors = resolvers.resolver_errors(r)
    if errors:
        raise _refusal(key, pack, "; ".join(errors))


def _check_entity_resolver(key: Key, r: entities.EntityResolver, pack: str) -> None:
    if r.name != key[1]:
        raise _refusal(key, pack, f"names entity resolver {r.name!r}")
    errors = entities.resolver_errors(r)
    if errors:
        raise _refusal(key, pack, "; ".join(errors))


def _entity_overlaps(found: Mapping[str, object], owner: Mapping[Key, str]) -> None:
    """Two resolvers on one axis are refused by both names and packs, across packs."""
    try:
        entities.EntityIndex(t for t in found.values() if isinstance(t, entities.EntityResolver))
    except entities.EntityOverlap as exc:
        packs = sorted({owner[(entities.ENTITY_RESOLVER, n)] for n in found})
        raise ContentRegistryError(f"{entities.ENTITY_RESOLVER} (packs {packs}): {exc}") from exc


def _overlaps(found: Mapping[str, object], owner: Mapping[Key, str]) -> None:
    """Two resolvers on one (route, kind) are refused by both names and packs, across packs."""
    try:
        resolvers.ResolverIndex(t for t in found.values() if isinstance(t, resolvers.ClaimResolver))
    except resolvers.ResolverOverlap as exc:
        packs = sorted({owner[(resolvers.CLAIM_RESOLVER, n)] for n in found})
        raise ContentRegistryError(f"{resolvers.CLAIM_RESOLVER} (packs {packs}): {exc}") from exc


#: a kind's own checks, run by `_held` after the type check (a new kind with checks adds a row)
_KIND_CHECKS: tuple[tuple[type, Callable[[Key, Any, str], None]], ...] = (
    (claims.ClaimProducer, _check_producer),
    (resolvers.ClaimResolver, _check_resolver),
    (entities.EntityResolver, _check_entity_resolver),
    (market.MarketActions, _check_market),
    (loops.LoopSpec, _check_loop),
    (publishers.Publisher, _check_publisher),
    (probes.WatchdogSpec, _check_probe),
    (corpus.RagCorpus, _check_corpus),
    (filters.ItemFilter, _check_filter),
    (items.ItemReader, _check_reader),
    (plugins.PromptPacks, _check_prompt_packs),
)


def _pin_errors(key: Key, pack: str, pins: Mapping[str, ContractVersion], since: ContractVersion) -> str | None:
    pin = pins.get(CONTRACT_ID)
    if pin is None:
        return (
            f"the pack's manifest pins no {CONTRACT_ID!r} contract "
            f'(`[contracts] {CONTRACT_ID} = "{CONTENT_CONTRACT}"`), so nothing checked it against this host'
        )
    if not satisfies(CONTENT_CONTRACT, pin):
        return f"pins {pin}; this host speaks {CONTENT_CONTRACT}"
    if pin < since:
        return f"kind {key[0]!r} arrived in {since}; the pack pins {pin}"
    return None


def check(report: PackReport) -> dict[str, dict[str, object]]:
    """Every `content_*` contribution of `report`, by kind then name, each held to its kind (a
    `SourceKind` comes back attributed to its pack); other kinds are not this contract's. Raises
    ContentRegistryError naming the key and its pack for: a kind this contract does not define, a
    contribution with no owning pack, a pack that pins no `content` or a pin this host does not
    satisfy or that predates the kind, a contribution that is not its kind's type or fails its
    kind's checks, two resolvers that settle one (route, kind), two entity resolvers on one
    axis, one pack id with golden entries from two contributions, one market-actions module
    contributed twice, a learning loop whose id is not its key's name, a publisher whose
    references do not resolve or whose voice prefix collides with another's, a probe whose id
    is not its key's name or that cannot evaluate, a rag corpus whose name is not its key's
    name or that claims a source tag another corpus claims, and an item filter whose name is not
    its key's name or that breaks `filters.filter_errors`, and an item reader whose name is not
    its key's name, that breaks `items.reader_errors`, or that claims a source another reader claims."""
    out: dict[str, dict[str, object]] = {}
    for key, thing in sorted(report.contributions.items(), key=lambda kv: kv[0]):
        if not key[0].startswith(PREFIX):
            continue
        pack = report.owner.get(key)
        if pack is None:
            raise _refusal(key, None, "no owning pack (not from a pack report)")
        spec = KINDS.get(key[0])
        if spec is None:
            raise _refusal(
                key, pack, f"content contract {CONTENT_CONTRACT} has no kind {key[0]!r} (kinds: {sorted(KINDS)})"
            )
        why = _pin_errors(key, pack, report.pins.get(pack, {}), spec.since)
        if why is not None:
            raise _refusal(key, pack, why)
        out.setdefault(key[0], {})[key[1]] = _held(key, thing, pack)
    _overlaps(out.get(resolvers.CLAIM_RESOLVER, {}), report.owner)
    _entity_overlaps(out.get(entities.ENTITY_RESOLVER, {}), report.owner)
    _golden_overlaps(out.get(plugins.PROMPT_PACKS, {}), report.owner)
    _market_overlaps(out.get(market.MARKET_ACTIONS, {}), report.owner)
    _publisher_refs(out, report.owner)
    _corpus_overlaps(out.get(corpus.RAG_CORPUS, {}), report.owner)
    _reader_overlaps(out.get(items.ITEM_READER, {}), report.owner)
    return out


def live_surface() -> dict[str, Any]:
    """The contract this distribution defines now, as a ledger entry."""
    return {
        "contract": str(CONTENT_CONTRACT),
        "id": CONTRACT_ID,
        "kinds": {n: {"since": str(k.since), "shape": shape_surface(k.shape)} for n, k in sorted(KINDS.items())},
        "values": {v.__qualname__: shape_surface(v) for v in sorted(VALUES, key=lambda t: t.__qualname__)},
    }


def evolution_errors(old: Mapping[str, Any], new: Mapping[str, Any]) -> list[str]:
    """Why `new` is NOT a compatible (minor) evolution of `old`; empty when it is."""
    errors: list[str] = []
    if new["id"] != old["id"]:
        errors.append(f"the contract id changed {old['id']!r} -> {new['id']!r}")
    for name, was in old["kinds"].items():
        now = new["kinds"].get(name)
        if now is None:
            errors.append(f"kind {name!r} was removed")
            continue
        if now["since"] != was["since"]:
            errors.append(f"kind {name!r}: since changed {was['since']} -> {now['since']}")
        errors += shape_errors(name, was["shape"], now["shape"])
    for name, was in old.get("values", {}).items():  # 1.0 recorded none
        now = new.get("values", {}).get(name)
        if now is None:
            errors.append(f"value type {name!r} was removed")
            continue
        errors += shape_errors(f"value {name}", was, now)
    errors += [
        f"kind {name!r}: new in {new['contract']} but since {now['since']}"
        for name, now in new["kinds"].items()
        if name not in old["kinds"] and now["since"] != new["contract"]
    ]
    return errors


def ledger_errors(entries: Sequence[Mapping[str, Any]] | None = None) -> list[str]:
    """The committed ledger (or `entries`) held to the rule and to the live surface; empty when it holds."""
    held = load_ledger("content_data", LEDGER_RESOURCE) if entries is None else entries
    errors = [
        f"kind {n!r}: since {k.since} is newer than the contract {CONTENT_CONTRACT}"
        for n, k in sorted(KINDS.items())
        if k.since > CONTENT_CONTRACT
    ]
    return errors + verify_ledger(
        held,
        live_surface(),
        CONTENT_CONTRACT,
        evolve=evolution_errors,
        regenerate="python -m content_data.contract surface",
    )


def main(argv: Sequence[str] | None = None) -> int:
    """`surface`: print the live entry. `verify`: exit 1 (each finding printed) unless the ledger holds."""
    parser = argparse.ArgumentParser(prog="python -m content_data.contract")
    parser.add_argument("command", choices=("surface", "verify"))
    args = parser.parse_args(argv)
    if args.command == "surface":
        sys.stdout.write(json.dumps(live_surface(), indent=2) + "\n")
        return 0
    errors = ledger_errors()
    for e in errors:
        print(e, file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":  # pragma: no cover - `main` is tested in-process
    raise SystemExit(main())
