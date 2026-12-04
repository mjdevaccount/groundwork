from __future__ import annotations

import copy
import importlib.metadata
import json
import logging
import pickle
import subprocess
import sys
import types
from typing import Any

import pytest

from market_ports import PluginLoadError, Provider
from market_ports import registry as reg
from market_ports.registry import BUILTINS, hookimpl, load_registry
from market_ports_tests.toy import adapter as toy

#: The roster, by name and in load order. An adapter dropped from (or added to) the roster fails here.
ROSTER = ("tradier", "yfinance", "fred", "cboe", "ssga", "forexfactory", "atlantafed", "financedatabase")


def _plugin(*providers: Provider) -> types.SimpleNamespace:
    @hookimpl
    def register_providers(register: Any) -> None:
        for p in providers:
            register(p)

    return types.SimpleNamespace(register_providers=register_providers)


def test_the_roster_is_pinned_by_name_and_order() -> None:
    assert tuple(BUILTINS) == ROSTER
    r = load_registry()
    assert r.plugins == ROSTER
    assert dict(r.origin) == dict.fromkeys(ROSTER, "builtin")
    assert {"tradier", "yfinance", "fred", "fred_graph", "cboe", "ssga", "forexfactory", "atlantafed"} <= set(
        r.providers
    )
    with pytest.raises(KeyError, match="no provider 'nope'"):
        r.get("nope")


def test_the_caller_plugins_load_after_the_roster_in_the_order_given() -> None:
    r = load_registry(plugins=[("toy", toy), ("mine", _plugin(Provider(name="extra")))])
    assert r.plugins == (*ROSTER, "toy", "mine")
    assert r.origin["toy"] == "caller" and r.origin["mine"] == "caller"
    assert r.get("toy") is toy.TOY and r.get("toy_backup") is toy.TOY_BACKUP


def test_the_pin_selects_from_the_roster_only() -> None:
    assert load_registry(pin="fred, cboe").plugins == ("fred", "cboe")  # roster order, not pin order
    assert load_registry(pin="").providers == {}
    assert load_registry(plugins=[("toy", toy)], pin="").plugins == ("toy",)  # the caller's always load
    with pytest.raises(PluginLoadError) as caught:
        load_registry(pin="fred, ghost, zeta")
    assert (caught.value.group, caught.value.plugin, caught.value.stage) == ("market_ports", "ghost,zeta", "pin")


def test_nothing_is_discovered_and_the_environment_never_pins(monkeypatch: pytest.MonkeyPatch) -> None:
    def installed(**_: Any) -> list[Any]:
        raise AssertionError("the registry read an installed entry-point group")

    monkeypatch.setattr(importlib.metadata, "entry_points", installed)
    monkeypatch.setenv("MARKET_PORTS_PLUGINS", "")  # the 0.12 variable: read by nobody now
    assert load_registry().plugins == ROSTER


def test_pluggy_is_not_a_dependency_and_the_registry_does_not_import_it() -> None:
    requires = importlib.metadata.requires("market-ports") or []
    assert not [r for r in requires if r.lower().startswith("pluggy")]
    assert not list(importlib.metadata.entry_points(group="market_ports"))
    code = "import sys, json, market_ports.registry; print(json.dumps('pluggy' in sys.modules))"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert json.loads(out.stdout.strip().splitlines()[-1]) is False


def test_a_roster_module_that_fails_to_import_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reg, "BUILTINS", {"broken": "market_ports_tests.toy.does_not_exist"})
    with pytest.raises(PluginLoadError, match=r"failed to import") as caught:
        load_registry()
    assert (caught.value.plugin, caught.value.stage) == ("broken", "import")


def test_duplicate_plugin_and_provider_names_raise_naming_both() -> None:
    with pytest.raises(PluginLoadError, match="'fred' registered by both 'fred' and 'dupe'") as caught:
        load_registry(plugins=[("dupe", _plugin(Provider(name="fred")))])
    assert (caught.value.plugin, caught.value.stage) == ("dupe", "duplicate")
    p = _plugin(Provider(name="a"))
    with pytest.raises(PluginLoadError, match="already loaded") as caught:
        load_registry(plugins=[("a", p), ("a", p)], pin="")
    assert caught.value.stage == "duplicate"
    with pytest.raises(PluginLoadError, match="already loaded") as caught:
        load_registry(plugins=[("cboe", toy)], pin="cboe")  # a caller plugin may not shadow the roster
    assert (caught.value.plugin, caught.value.stage) == ("cboe", "duplicate")


def test_a_hook_that_raises_or_registers_junk_raises() -> None:
    @hookimpl
    def register_providers(register: Any) -> None:
        raise RuntimeError("plugin bug")

    with pytest.raises(PluginLoadError, match="register_providers raised") as caught:
        load_registry(plugins=[("bad", types.SimpleNamespace(register_providers=register_providers))], pin="")
    assert (caught.value.plugin, caught.value.stage) == ("bad", "hook")
    with pytest.raises(PluginLoadError, match="not a Provider") as caught:
        load_registry(plugins=[("junk", _plugin("toy"))], pin="")  # type: ignore[arg-type]
    assert caught.value.stage == "register"


def test_a_missing_or_misspelled_hook_raises_pending() -> None:
    @hookimpl
    def register_provider(register: Any) -> None:  # typo of the hook name
        return None

    with pytest.raises(PluginLoadError, match="implements no register_providers") as caught:
        load_registry(plugins=[("typo", types.SimpleNamespace(register_provider=register_provider))], pin="")
    assert (caught.value.plugin, caught.value.stage) == ("typo", "pending")


def test_a_hook_that_cannot_take_register_raises_at_register() -> None:
    def register_providers(add: Any) -> None:  # the wrong argument name
        return None

    with pytest.raises(PluginLoadError, match="cannot take `register`") as caught:
        load_registry(plugins=[("odd", types.SimpleNamespace(register_providers=register_providers))], pin="")
    assert (caught.value.plugin, caught.value.stage) == ("odd", "register")


def test_the_error_carries_group_plugin_and_stage_and_survives_pickle_and_copy() -> None:
    err = PluginLoadError("boom", plugin="p", stage="hook")
    assert (err.group, err.plugin, err.stage, err.name) == ("market_ports", "p", "hook", "p")
    assert str(err) == "plugin 'p' in group 'market_ports' failed at hook: boom"
    assert isinstance(err, ImportError)
    for back in (pickle.loads(pickle.dumps(err)), copy.copy(err)):
        assert (str(back), back.group, back.plugin, back.stage) == (str(err), "market_ports", "p", "hook")
    with pytest.raises(ValueError, match="unknown plugin load stage"):
        PluginLoadError("x", plugin="p", stage="bogus")  # type: ignore[arg-type]


def test_an_async_or_generator_hook_raises_instead_of_registering_nothing() -> None:
    async def coroutine_hook(register: Any) -> None:
        return None

    def generator_hook(register: Any) -> Any:
        yield register

    class Returns:
        def register_providers(self, register: Any) -> object:
            return iter(())

    for hook in (coroutine_hook, generator_hook):
        with pytest.raises(PluginLoadError, match="plain function") as caught:
            load_registry(plugins=[("odd", types.SimpleNamespace(register_providers=hook))], pin="")
        assert caught.value.stage == "register"
    with pytest.raises(PluginLoadError, match="returned tuple_iterator, not None") as caught:
        load_registry(plugins=[("odd", Returns())], pin="")
    assert caught.value.stage == "register"


def test_every_load_logs_the_loaded_set(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="market_ports.registry"):
        load_registry(plugins=[("toy", toy)], pin="fred")
    (record,) = [r for r in caplog.records if r.name == "market_ports.registry"]
    assert record.getMessage() == "plugins_loaded group=market_ports plugins=fred(builtin),toy(caller)"
    assert record.__dict__["origin"] == {"fred": "builtin", "toy": "caller"}
