"""content_data.market (content 1.5): a pack's work-market producers as a contribution."""

from __future__ import annotations

import re
import types

import pytest

from content_data import market
from content_data.contract import CONTENT_CONTRACT, CONTRACT_ID, check
from content_data.market import MARKET_ACTIONS, MarketActions, MarketOverlap, market_builtins, market_errors
from content_data.registry.loader import ContentRegistryError
from content_data_tests.synthetic.report import Report, report
from pack_contracts.contract import ContractVersion


def _plugin(name: str = "p") -> types.ModuleType:
    mod = types.ModuleType(name)
    mod.market_actions = lambda: ()
    return mod


def test_a_contribution_is_a_name_and_a_plugin() -> None:
    m = MarketActions("radar", _plugin())
    assert m.kind == MARKET_ACTIONS and market_errors(m) == []


@pytest.mark.parametrize(
    ("value", "needle"),
    [
        (MarketActions("", _plugin()), "is not a contribution name"),
        (MarketActions("radar", object()), "has no callable market_actions hook"),
        (MarketActions("radar", types.SimpleNamespace(market_actions="nope")), "has no callable market_actions hook"),
    ],
)
def test_market_errors_names_each_break(value: MarketActions, needle: str) -> None:
    assert any(needle in e for e in market_errors(value))


def test_builtins_are_name_ordered_pairs_and_refuse_one_module_twice() -> None:
    a, b = _plugin("a"), _plugin("b")
    got = market_builtins({"zeta": MarketActions("zeta", a), "alpha": MarketActions("alpha", b)})
    assert got == (("alpha", b), ("zeta", a))
    assert market_builtins([MarketActions("one", a), object()]) == (("one", a),)  # type: ignore[list-item]
    with pytest.raises(MarketOverlap, match="'x' and 'y'"):
        market_builtins([MarketActions("x", a), MarketActions("y", a)])


def test_check_holds_a_contribution_to_the_kind() -> None:
    ok = MarketActions("radar", _plugin())
    assert check(report({(MARKET_ACTIONS, "radar"): ok}))[MARKET_ACTIONS] == {"radar": ok}
    with pytest.raises(ContentRegistryError, match=r"content_market_actions/radar \(pack 'house-pack'\): .*hook"):
        check(report({(MARKET_ACTIONS, "radar"): MarketActions("radar", object())}))
    with pytest.raises(ContentRegistryError, match="names market actions 'other'"):
        check(report({(MARKET_ACTIONS, "radar"): MarketActions("other", _plugin())}))
    with pytest.raises(ContentRegistryError, match=r"a str, not a MarketActions"):
        check(report({(MARKET_ACTIONS, "radar"): "radar"}))


def test_a_pack_pinning_an_older_contract_cannot_contribute_the_kind() -> None:
    old = report({(MARKET_ACTIONS, "radar"): MarketActions("radar", _plugin())}, pin=ContractVersion(1, 4))
    with pytest.raises(ContentRegistryError, match=re.escape("arrived in 1.5; the pack pins 1.4")):
        check(old)


def test_check_refuses_one_module_from_two_packs() -> None:
    shared = _plugin()
    ka, kb = (MARKET_ACTIONS, "a"), (MARKET_ACTIONS, "b")
    pin = {CONTRACT_ID: CONTENT_CONTRACT}
    two = Report({ka: MarketActions("a", shared), kb: MarketActions("b", shared)},
                 {ka: "radar", kb: "house"}, {"radar": pin, "house": pin})  # fmt: skip
    with pytest.raises(ContentRegistryError, match=re.escape("content_market_actions (packs ['house', 'radar'])")):
        check(two)
    apart = Report({ka: MarketActions("a", _plugin()), kb: MarketActions("b", _plugin())},
                   {ka: "radar", kb: "house"}, {"radar": pin, "house": pin})  # fmt: skip
    assert sorted(check(apart)[MARKET_ACTIONS]) == ["a", "b"]


def test_the_module_says_what_it_exports() -> None:
    assert set(market.__all__) == {
        "MARKET_ACTIONS",
        "MarketActions",
        "MarketOverlap",
        "market_builtins",
        "market_errors",
    }
