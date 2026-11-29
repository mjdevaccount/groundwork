from __future__ import annotations

import types
from importlib.metadata import EntryPoint
from typing import Any

import pytest

from market_ports import PluginLoadError, Provider
from market_ports import registry as reg
from market_ports.registry import hookimpl, load_registry
from market_ports_tests.toy import adapter as toy

TOY_EP = EntryPoint(name="toy", value="market_ports_tests.toy.adapter", group=reg.ENTRY_POINT_GROUP)
BROKEN_EP = EntryPoint(name="broken", value="market_ports_tests.toy.does_not_exist", group=reg.ENTRY_POINT_GROUP)


@pytest.fixture
def installed(monkeypatch: pytest.MonkeyPatch) -> list[EntryPoint]:
    eps: list[EntryPoint] = [TOY_EP]
    monkeypatch.setattr(reg, "entry_points", lambda group: [e for e in eps if e.group == group])
    return eps


def _plugin(*providers: Provider) -> types.SimpleNamespace:
    @hookimpl
    def register_providers(register: Any) -> None:
        for p in providers:
            register(p)

    return types.SimpleNamespace(register_providers=register_providers)


def test_entry_point_plugins_register_their_providers(installed: list[EntryPoint]) -> None:
    r = load_registry()
    assert r.plugins == ("toy",)
    assert set(r.providers) == {"toy", "toy_backup"}
    assert r.get("toy") is toy.TOY
    with pytest.raises(KeyError, match="no provider 'nope'"):
        r.get("nope")


def test_a_plugin_that_fails_to_import_raises(installed: list[EntryPoint]) -> None:
    installed.append(BROKEN_EP)
    with pytest.raises(PluginLoadError, match=r"'broken'.*failed to load"):
        load_registry()


def test_the_pin_loads_exactly_the_named_plugins(installed: list[EntryPoint]) -> None:
    installed.append(BROKEN_EP)
    assert load_registry(pin="toy").plugins == ("toy",)  # the broken one is never imported
    assert load_registry(pin="").providers == {}


def test_the_environment_never_pins(installed: list[EntryPoint], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MARKET_PORTS_PLUGINS", "")  # the 0.12 variable: read by nobody now
    assert load_registry().plugins == ("toy",)


def test_a_pinned_plugin_that_is_not_installed_raises(installed: list[EntryPoint]) -> None:
    with pytest.raises(PluginLoadError, match="names \\['ghost'\\]"):
        load_registry(pin="toy, ghost")


def test_two_entry_points_with_one_name_raise(installed: list[EntryPoint]) -> None:
    installed.append(EntryPoint(name="toy", value="other_vendor.plugin", group=reg.ENTRY_POINT_GROUP))
    with pytest.raises(PluginLoadError, match="share the entry-point name 'toy'"):
        load_registry()
    installed[-1] = TOY_EP  # the same target seen twice (one distribution on two paths) is one plugin
    assert load_registry().plugins == ("toy",)


def test_in_process_plugins_and_duplicate_names(installed: list[EntryPoint]) -> None:
    extra = Provider(name="extra")
    r = load_registry(plugins=[("mine", _plugin(extra))], pin="")
    assert r.plugins == ("mine",) and r.get("extra") is extra
    with pytest.raises(PluginLoadError, match="'toy' registered by both"):
        load_registry(plugins=[("dupe", _plugin(Provider(name="toy")))])


def test_a_hook_that_raises_or_registers_junk_raises(installed: list[EntryPoint]) -> None:
    @hookimpl
    def register_providers(register: Any) -> None:
        raise RuntimeError("plugin bug")

    with pytest.raises(PluginLoadError, match="failed in register_providers"):
        load_registry(plugins=[("bad", types.SimpleNamespace(register_providers=register_providers))], pin="")
    with pytest.raises(PluginLoadError, match="not a Provider"):
        load_registry(plugins=[("junk", _plugin("toy"))], pin="")  # type: ignore[arg-type]


def test_an_unknown_hook_name_raises(installed: list[EntryPoint]) -> None:
    @hookimpl
    def register_provider(register: Any) -> None:  # typo of the hook name
        return None

    with pytest.raises(PluginLoadError, match="unknown hook"):
        load_registry(plugins=[("typo", types.SimpleNamespace(register_provider=register_provider))], pin="")


def test_registering_one_plugin_twice_raises(installed: list[EntryPoint]) -> None:
    p = _plugin(Provider(name="a"))
    with pytest.raises(PluginLoadError, match="could not be registered"):
        load_registry(plugins=[("a", p), ("a", p)], pin="")


def test_entry_points_can_be_skipped(installed: list[EntryPoint]) -> None:
    assert load_registry(use_entry_points=False).plugins == ()
