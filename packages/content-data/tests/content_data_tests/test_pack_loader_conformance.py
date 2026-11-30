"""EVERY content kind crosses the real pack loader (`platform_kit.packs.survey`), then `check`.

The class this closes: a kind whose tests built the pack report BY HAND (`synthetic.report`) and
never crossed the loader. content 1.9's probe shipped that way -- its `WatchdogSpec` had no `kind`
and no `name`, so `platform_kit.packs` refused every one at load while every content test passed.
Here one synthetic pack contributes one sample of EVERY kind in `KINDS` through an installed-shape
manifest and a pluggy plugin; a kind added without a sample fails the first test, and a kind the
loader refuses fails the second, before any host meets it."""

from __future__ import annotations

import types
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from content_data import claims, entities, filters, items, loops, market, probes, publishers, resolvers
from content_data.contract import CONTENT_CONTRACT, CONTRACT_ID, KINDS, SPEAKS, check
from content_data.rag import corpus
from content_data.registry import configs, plugins
from content_data_tests.synthetic import domain
from pack_contracts import hookimpl
from pack_contracts.hooks import contribution_key
from platform_kit.packs import survey
from platform_kit.testing.plugin_conformance import FakeEntryPoint

PACK = "house"


@dataclass(frozen=True)
class _Config:
    kind: str
    name: str
    content_yaml: Path
    source_model: type
    builtins: tuple[tuple[str, object], ...]


async def _no_claims(window: Any, *, ports: Any) -> claims.ClaimBatch:
    return claims.ClaimBatch(rows=0, drafts=(), counts={})


async def _no_items(source: str, *, subject: Any, limit: int, ports: Any) -> tuple[items.ItemRow, ...]:
    return ()


async def _not_yet(claim: Any, *, ports: Any, known_by: datetime) -> None:
    return None


def _nobody(mention: str, *, context: Mapping[str, Any], as_of: datetime | None) -> entities.Refused:
    return entities.Refused("product", "unknown")


async def _quiet(session: object) -> probes.Probe:
    return probes.Probe(probes.Status.OK, "the queue drained")


def _market_plugin() -> types.ModuleType:
    mod = types.ModuleType("house_market")
    mod.market_actions = lambda: ()
    return mod


def _samples(prompt_root: Path) -> dict[str, Callable[[], object]]:
    """One well-formed contribution of every content kind, by kind."""
    loop = loops.Slot
    return {
        configs.KIND: lambda: _Config(configs.KIND, PACK, domain.CONTENT_YAML, domain.HouseSource, domain.BUILTINS),
        plugins.SOURCE_KIND: lambda: plugins.SourceKind(
            "meter", domain.MeterAttributes, transport="api", normalize=domain.normalize_meter
        ),
        plugins.PROMPT_PACKS: lambda: plugins.PromptPacks(PACK, prompt_root),
        claims.CLAIM_PRODUCER: lambda: claims.ClaimProducer("meter_calls", PACK, ("direction",), _no_claims),
        resolvers.CLAIM_RESOLVER: lambda: resolvers.ClaimResolver("path", ("intraday",), ("direction",), _not_yet),
        entities.ENTITY_RESOLVER: lambda: entities.EntityResolver("products", "product", ("unknown",), _nobody),
        market.MARKET_ACTIONS: lambda: market.MarketActions(PACK, _market_plugin()),
        loops.LEARNING_LOOP: lambda: loops.LoopSpec(
            id="house-hits",
            title="house hit rate",
            domain=PACK,
            status="closed",
            predict=loop("house.picks", "house.picks", "created_at", trigger="flow:house_pick"),
            resolve=loop("house.grade", "house.grades", "graded_at", trigger="daemon:house.grade"),
            score=loop("house.score", "house.scores", "scored_at", trigger="job:house_score"),
            consume=loop("house.weight_flag"),
            surface=loop("/house/hits", trigger="ui"),
        ),
        publishers.PUBLISHER: lambda: publishers.Publisher(
            PACK, PACK, prompt_root=PACK, prompt_overrides={}, branding={"label": "House"}
        ),
        probes.PROBE: lambda: probes.WatchdogSpec(
            "notes-parked",
            description="an item the extractor gave up on",
            owner="service",
            severity="p3",
            market_gated=False,
            probe=_quiet,
            kind=probes.PROBE,
        ),
        corpus.RAG_CORPUS: lambda: corpus.RagCorpus("notes", ("notes", "notes_daily"), label="House notes"),
        filters.ITEM_FILTER: lambda: filters.ItemFilter(
            "notes-stub", ("notes",), reasons=("stub",), refuse=lambda i, r: None
        ),
        items.ITEM_READER: lambda: items.ItemReader("notes-stub", ("notes",), items=_no_items),
    }


def _manifest(keys: list[tuple[str, str]]) -> str:
    provides: dict[str, list[str]] = {}
    for kind, name in keys:
        provides.setdefault(kind, []).append(name)
    body = "".join(f"{k} = {sorted(v)!r}\n" for k, v in sorted(provides.items()))
    return (
        f'id = "{PACK}"\nversion = "1.0.0"\ncontract = "1.1"\ntier = "loads"\n'
        f'[provides]\n{body}[contracts]\n{CONTRACT_ID} = "{CONTENT_CONTRACT}"\n'
    )


@dataclass(frozen=True)
class _ManifestEntryPoint:
    """The slice of an installed manifest entry point `read_manifest` reads (it never loads it)."""

    name: str
    value: str

    @property
    def dist(self) -> Any:
        return types.SimpleNamespace(name="house-pack", version="1.0.0")


@pytest.fixture
def prompt_root(tmp_path: Path) -> Path:
    root = tmp_path / "prompts"
    root.mkdir()
    return root


def test_every_kind_has_a_loader_sample(prompt_root: Path) -> None:
    """A kind added to `KINDS` without a sample here fails: it would ship loader-blind."""
    assert set(_samples(prompt_root)) == set(KINDS)


def test_every_kind_crosses_the_pack_loader_and_check(
    tmp_path: Path, prompt_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    things = [make() for make in _samples(prompt_root).values()]
    keys = [contribution_key(t) for t in things]
    assert [k[0] for k in keys] == list(_samples(prompt_root)), "a sample's kind is not the kind it stands for"

    site = tmp_path / "site"
    (site / "house_pack").mkdir(parents=True)
    (site / "house_pack" / "__init__.py").write_text("", encoding="utf-8")
    (site / "house_pack" / "pack.toml").write_text(_manifest(keys), encoding="utf-8")
    monkeypatch.syspath_prepend(str(site))

    plugin = types.ModuleType("house_pack_plugin")

    @hookimpl
    def register_contributions(register: Callable[[object], None]) -> None:
        for thing in things:
            register(thing)

    plugin.register_contributions = register_contributions

    got = survey(
        pin=None,
        manifest_entry_points=lambda: [_ManifestEntryPoint(PACK, "house_pack:pack.toml")],
        plugin_entry_points=lambda: [FakeEntryPoint(PACK, target=plugin)],
        contracts=SPEAKS,
    )
    assert got.ok, got.render()
    assert [(s.pack, s.state) for s in got.statuses] == [(PACK, "loaded")]
    assert set(got.contributions) == set(keys)
    assert got.pins == {PACK: {CONTRACT_ID: CONTENT_CONTRACT}}

    held = check(got)
    assert set(held) == set(KINDS)
    assert {(kind, name) for kind, by_name in held.items() for name in by_name} == set(keys)
