"""The claim resolver (`content_data.resolvers`) and its kind: the dispatcher picks the ONE resolver
per (route, kind) and every rule fires by name in both directions (a known route with no rule for
the kind is `na`; an unknown route stays queued and degrades the unit; None turns into `na` only
past `give_up`; a raise stays queued and degrades), and `check` holds a `ClaimResolver` to its kind,
to the 1.2 pin, and refuses two resolvers on one (route, kind) across packs."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from content_data import observe
from content_data.contract import check
from content_data.registry.loader import ContentRegistryError
from content_data.resolvers import (
    ANY_KIND,
    CLAIM_RESOLVER,
    NO_RULE,
    ClaimResolver,
    DueClaim,
    Resolved,
    ResolverIndex,
    ResolverOverlap,
    resolve_with,
)
from content_data_tests.synthetic.report import Report, report
from pack_contracts.contract import ContractVersion

T0 = datetime(2026, 1, 5, 15, 0, tzinfo=UTC)
NOW = T0 + timedelta(days=2)


async def _up(claim: DueClaim, *, ports: Any, known_by: datetime) -> Resolved | None:
    return Resolved("up", claim.value_text == "up", (("seen", ports.get("seen")),))


async def _not_yet(claim: DueClaim, *, ports: Any, known_by: datetime) -> Resolved | None:
    return None


async def _boom(claim: DueClaim, *, ports: Any, known_by: datetime) -> Resolved | None:
    raise RuntimeError("tape read failed")


def _resolver(**over: Any) -> ClaimResolver:
    fields: dict[str, Any] = {"name": "path", "routes": ("intraday",), "kinds": ("direction",), "resolve": _up}
    return ClaimResolver(**(fields | over))


def _claim(**over: Any) -> DueClaim:
    fields: dict[str, Any] = {"claim_id": "7", "route": "intraday", "subject": "meter-1", "kind": "direction",
                              "asserted_at": T0, "horizon": timedelta(hours=1), "value_text": "up",
                              "p": 0.6}  # fmt: skip
    return DueClaim(**(fields | over))


class _Sink:
    def __init__(self) -> None:
        self.marks: list[str] = []

    def degraded(self, reason: str) -> bool:
        self.marks.append(reason)
        return True

    def note(self, **attrs: Any) -> bool:
        return True


@pytest.fixture
def sink() -> Iterator[_Sink]:
    s = _Sink()
    prev = observe.install(s)
    yield s
    observe.install(prev)


async def _run(index: ResolverIndex, claim: DueClaim, now: datetime = NOW) -> Resolved | None:
    return await resolve_with(index, claim, ports={"seen": "tape-1"}, known_by=now)


# --- the dispatcher: one resolver per (route, kind) ------------------------------------------------


async def test_the_one_resolver_for_route_and_kind_settles_the_claim(sink: _Sink) -> None:
    got = await _run(ResolverIndex([_resolver()]), _claim())
    assert got == Resolved("up", True, (("seen", "tape-1"),))
    assert sink.marks == []


async def test_a_known_route_with_no_rule_for_the_kind_is_na_not_a_guess(sink: _Sink) -> None:
    assert await _run(ResolverIndex([_resolver()]), _claim(kind="range")) is NO_RULE
    assert NO_RULE.outcome == "na" and NO_RULE.matched is None
    assert sink.marks == []


async def test_an_unknown_route_stays_queued_and_degrades_the_unit(sink: _Sink) -> None:
    assert await _run(ResolverIndex([_resolver()]), _claim(route="daily")) is None
    assert sink.marks == ["claim 7: no resolver settles route 'daily'"]


async def test_any_kind_takes_every_kind_on_its_routes_only(sink: _Sink) -> None:
    index = ResolverIndex([_resolver(routes=("cards",), kinds=(ANY_KIND,))])
    assert (await _run(index, _claim(route="cards", kind="setup"))) == Resolved("up", True, (("seen", "tape-1"),))
    assert await _run(index, _claim(route="intraday")) is None  # its route only
    assert len(sink.marks) == 1


async def test_none_stays_queued_until_give_up_then_na(sink: _Sink) -> None:
    index = ResolverIndex([_resolver(resolve=_not_yet, give_up=timedelta(days=21))])
    end = T0 + timedelta(hours=1)
    assert await _run(index, _claim(), now=end + timedelta(days=21) - timedelta(seconds=1)) is None
    gave = await _run(index, _claim(), now=end + timedelta(days=21))
    assert gave is not None and (gave.outcome, gave.matched) == ("na", None)
    assert dict(gave.detail) == {"why": "gave_up"}


async def test_without_give_up_none_stays_queued_forever(sink: _Sink) -> None:
    index = ResolverIndex([_resolver(resolve=_not_yet)])
    assert await _run(index, _claim(), now=T0 + timedelta(days=3650)) is None


async def test_a_resolver_that_raises_stays_queued_and_degrades(sink: _Sink) -> None:
    assert await _run(ResolverIndex([_resolver(resolve=_boom)]), _claim()) is None
    assert sink.marks == ["resolver path on claim 7: RuntimeError: tape read failed"]


async def test_known_by_must_be_aware() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        await _run(ResolverIndex([_resolver()]), _claim(), now=datetime(2026, 1, 9))  # noqa: DTZ001


def test_due_claim_reads_its_detail_and_horizon() -> None:
    c = _claim(detail=(("p_raw", 0.7),))
    assert c.get("p_raw") == 0.7 and c.get("missing", "d") == "d"
    assert c.horizon_end == T0 + timedelta(hours=1)


@pytest.mark.parametrize(
    "second",
    [
        _resolver(name="other"),
        _resolver(name="other", kinds=(ANY_KIND,)),
        _resolver(name="other", routes=("daily", "intraday"), kinds=("direction", "level")),
    ],
    ids=["same-pair", "wildcard-over-named", "one-of-many"],
)
def test_two_resolvers_on_one_route_and_kind_are_refused(second: ClaimResolver) -> None:
    with pytest.raises(ResolverOverlap, match="both settle intraday/"):
        ResolverIndex([_resolver(), second])
    with pytest.raises(ResolverOverlap):
        ResolverIndex([second, _resolver()])  # order never decides


def test_disjoint_resolvers_share_an_index() -> None:
    index = ResolverIndex([_resolver(), _resolver(name="lvl", kinds=("level",)),
                           _resolver(name="bars", routes=("daily",))])  # fmt: skip
    assert index.routes == {"intraday", "daily"}
    assert index.find("intraday", "level").name == "lvl"  # type: ignore[union-attr]
    assert index.find("daily", "direction").name == "bars"  # type: ignore[union-attr]


# --- the kind: check holds a ClaimResolver ------------------------------------------------------------


def test_check_holds_a_claim_resolver_pinned_1_2() -> None:
    r = _resolver()
    assert check(report({(CLAIM_RESOLVER, "path"): r})) == {CLAIM_RESOLVER: {"path": r}}


def test_a_pack_pinning_1_1_cannot_contribute_a_claim_resolver() -> None:
    with pytest.raises(ContentRegistryError, match=r"arrived in 1\.2; the pack pins 1\.1"):
        check(report({(CLAIM_RESOLVER, "path"): _resolver()}, pin=ContractVersion(1, 1)))


@pytest.mark.parametrize(
    ("over", "needle"),
    [
        ({"name": "else"}, "names resolver 'else'"),
        ({"routes": ()}, "routes () must be one or more"),
        ({"routes": ("Intra Day",)}, "must be one or more [a-z0-9_-] slugs"),
        ({"kinds": ()}, "declares no claim kinds"),
        ({"kinds": (ANY_KIND, "level")}, "mix '*' with named kinds"),
        ({"resolve": "not-a-function"}, "resolve is not callable"),
        ({"give_up": timedelta(0)}, "must be a positive timedelta or None"),
    ],
)
def test_check_refuses_a_malformed_resolver_by_name(over: dict[str, Any], needle: str) -> None:
    with pytest.raises(ContentRegistryError, match=r"content_claim_resolver/path \(pack 'house-pack'\)") as exc:
        check(report({(CLAIM_RESOLVER, "path"): _resolver(**over)}))
    assert needle in str(exc.value)


def test_check_refuses_overlapping_resolvers_across_packs() -> None:
    contributions = {(CLAIM_RESOLVER, "path"): _resolver(), (CLAIM_RESOLVER, "other"): _resolver(name="other")}
    owner = {(CLAIM_RESOLVER, "path"): "pack-a", (CLAIM_RESOLVER, "other"): "pack-b"}
    pins = {p: {"content": ContractVersion(1, 2)} for p in ("pack-a", "pack-b")}
    with pytest.raises(ContentRegistryError, match=r"packs \['pack-a', 'pack-b'\]\): resolvers 'other' and 'path'"):
        check(Report(contributions, owner, pins))
