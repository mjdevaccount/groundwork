"""The provider registry: pluggy plugins discovered through the `market_ports` entry-point group.

A plugin is any module or object with a `register_providers(register)` hook implementation:

    from market_ports.registry import hookimpl

    @hookimpl
    def register_providers(register):
        register(MY_PROVIDER)

and is installed by declaring it in its package metadata:

    [project.entry-points.market_ports]
    my_vendor = "my_package.plugin"

Loading is strict. A plugin that fails to import, a hook that raises, an unknown hook name, two
providers with one name, or a pinned plugin that is not installed each raise `PluginLoadError`: a
provider that silently did not load is indistinguishable from one the vendor dropped.

`MARKET_PORTS_PLUGINS` pins the set: unset loads every installed plugin; a comma-separated list
loads exactly those entry-point names; an empty value loads none (tests).
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable, Mapping
from importlib.metadata import EntryPoint, entry_points
from types import MappingProxyType

import pluggy

from market_ports.errors import PluginLoadError
from market_ports.provider import Provider

__all__ = [
    "ENTRY_POINT_GROUP",
    "PIN_ENV",
    "ProviderSpec",
    "Registry",
    "hookimpl",
    "hookspec",
    "load_registry",
]

#: The pluggy project name and the entry-point group plugins are installed under.
ENTRY_POINT_GROUP = "market_ports"
#: The environment variable that pins which entry-point plugins load.
PIN_ENV = "MARKET_PORTS_PLUGINS"

#: Marks the hook specification.
hookspec: pluggy.HookspecMarker = pluggy.HookspecMarker(ENTRY_POINT_GROUP)
#: Marks a plugin's hook implementation (`@hookimpl def register_providers(register): ...`).
hookimpl: pluggy.HookimplMarker = pluggy.HookimplMarker(ENTRY_POINT_GROUP)


class ProviderSpec:
    """The hook specification plugins implement."""

    @hookspec
    def register_providers(self, register: Callable[[Provider], None]) -> None:
        """Call `register(provider)` once per `Provider` the plugin contributes."""


class Registry:
    """The providers every loaded plugin registered, by name. Immutable once loaded.

    Attributes:
        providers: provider name -> `Provider`.
        plugins: the names of the plugins that were loaded, in load order.
    """

    def __init__(self, providers: Mapping[str, Provider], plugins: Iterable[str]) -> None:
        self.providers: Mapping[str, Provider] = MappingProxyType(dict(providers))
        self.plugins: tuple[str, ...] = tuple(plugins)

    def get(self, name: str) -> Provider:
        """The provider called `name`.

        Raises:
            KeyError: no loaded plugin registered it.
        """
        try:
            return self.providers[name]
        except KeyError:
            raise KeyError(f"no provider {name!r}; loaded: {sorted(self.providers)}") from None


def _pinned(pin: str | None) -> set[str] | None:
    if pin is None:
        return None
    return {p.strip() for p in pin.split(",") if p.strip()}


def _selected(eps: Iterable[EntryPoint], pin: str | None) -> list[EntryPoint]:
    available = {ep.name: ep for ep in eps}
    wanted = _pinned(pin)
    if wanted is None:
        return [available[n] for n in sorted(available)]
    absent = sorted(wanted - set(available))
    if absent:
        raise PluginLoadError(f"{PIN_ENV} pins {absent}, which are not installed (installed: {sorted(available)})")
    return [available[n] for n in sorted(wanted)]


def load_registry(
    *,
    plugins: Iterable[tuple[str, object]] = (),
    use_entry_points: bool = True,
    pin: str | None = None,
) -> Registry:
    """Load every plugin and collect the providers they register.

    Args:
        plugins: extra in-process plugins as `(name, plugin)` pairs, registered after entry points.
        use_entry_points: discover installed plugins in the `market_ports` entry-point group.
        pin: overrides `MARKET_PORTS_PLUGINS` (None reads the environment).

    Raises:
        PluginLoadError: a plugin failed to load or to register, a pinned plugin is missing,
            or two providers share a name.
    """
    pm = pluggy.PluginManager(ENTRY_POINT_GROUP)
    pm.add_hookspecs(ProviderSpec)
    loaded: list[str] = []
    if use_entry_points:
        pin_value = pin if pin is not None else os.environ.get(PIN_ENV)
        for ep in _selected(entry_points(group=ENTRY_POINT_GROUP), pin_value):
            try:
                plugin = ep.load()
            except Exception as exc:
                raise PluginLoadError(f"plugin {ep.name!r} ({ep.value}) failed to load: {exc!r}") from exc
            _register(pm, ep.name, plugin)
            loaded.append(ep.name)
    for name, plugin in plugins:
        _register(pm, name, plugin)
        loaded.append(name)
    try:
        pm.check_pending()
    except pluggy.PluginValidationError as exc:
        raise PluginLoadError(f"a plugin implements an unknown hook: {exc}") from exc

    providers: dict[str, Provider] = {}
    owner: dict[str, str] = {}

    for impl in pm.hook.register_providers.get_hookimpls():
        name = impl.plugin_name

        def register(provider: Provider, _plugin: str = name) -> None:
            if not isinstance(provider, Provider):
                raise PluginLoadError(f"plugin {_plugin!r} registered {provider!r}, not a Provider")
            if provider.name in providers:
                raise PluginLoadError(
                    f"provider {provider.name!r} registered by both {owner[provider.name]!r} and {_plugin!r}"
                )
            providers[provider.name] = provider
            owner[provider.name] = _plugin

        try:
            impl.function(register=register)
        except PluginLoadError:
            raise
        except Exception as exc:
            raise PluginLoadError(f"plugin {name!r} failed in register_providers: {exc!r}") from exc
    return Registry(providers, loaded)


def _register(pm: pluggy.PluginManager, name: str, plugin: object) -> None:
    try:
        pm.register(plugin, name=name)
    except (ValueError, pluggy.PluginValidationError) as exc:
        raise PluginLoadError(f"plugin {name!r} could not be registered: {exc}") from exc
