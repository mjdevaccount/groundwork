"""The provider registry: the built-in roster, then the caller's own plugins. No discovery.

A plugin is any module or object with a `register_providers(register)` function that calls
`register(provider)` once per `Provider` it contributes:

    from market_ports.registry import hookimpl

    @hookimpl
    def register_providers(register):
        register(MY_PROVIDER)

The package's own adapters are the built-in roster (`BUILTINS`, name -> module). A provider from
another distribution is never discovered: the host that composes the process imports it and hands
it in, `load_registry(plugins=[("my_vendor", my_package.plugin)])`. Loading code from another
distribution is the host's plugin engine's job, not this library's.

Invariants:
    - Load order is fixed: the roster in `BUILTINS` order, then `plugins` in the order given. No
      order derives from a set or from what is installed.
    - The pin selects from the roster only: None loads all of it, `""` none of it, `"a,b"` exactly
      those; a pinned name the roster does not hold raises. The caller's `plugins` always load. The
      library reads no environment variable.
    - Loading is strict. Every failure raises `PluginLoadError` naming its group, plugin and stage:
      `import` (a roster module failed to import), `register` (a hook that is not a plain function
      taking `register` and returning None, or a registered object that is not a `Provider`), `hook` (the hook raised),
      `duplicate` (two plugins with one name, or one provider name registered twice; both owners
      are named), `pin`, `pending` (the plugin has no `register_providers`). A provider that
      silently did not load is indistinguishable from one the vendor dropped.
    - The loaded set is logged once, at INFO, as `plugins_loaded` on the `market_ports.registry`
      logger, and kept on the `Registry` (`plugins`, `origin`).
"""

from __future__ import annotations

import importlib
import inspect
import logging
from collections.abc import Callable, Iterable, Mapping
from types import MappingProxyType
from typing import Any

from market_ports.errors import PluginLoadError
from market_ports.provider import Provider

__all__ = [
    "BUILTINS",
    "GROUP",
    "Registry",
    "hookimpl",
    "load_registry",
]

#: The registry's name, carried by every `PluginLoadError` and the `plugins_loaded` log line.
GROUP = "market_ports"

#: The built-in roster: plugin name -> the adapter module that registers it, in load order. Each
#: module imports its vendor library only when it first fetches, so every one loads on a core-only
#: install.
BUILTINS: Mapping[str, str] = MappingProxyType(
    {
        "tradier": "market_ports.adapters.tradier.plugin",
        "yfinance": "market_ports.adapters.yahoo",
        "fred": "market_ports.adapters.fred",
        "cboe": "market_ports.adapters.cboe",
        "ssga": "market_ports.adapters.ssga",
        "forexfactory": "market_ports.adapters.forexfactory",
        "atlantafed": "market_ports.adapters.atlantafed",
        "financedatabase": "market_ports.adapters.financedatabase",
    }
)

#: The origin recorded for a roster plugin and for one the caller handed in.
_BUILTIN = "builtin"
_CALLER = "caller"

log: logging.Logger = logging.getLogger("market_ports.registry")


def hookimpl[F: Callable[..., Any]](fn: F) -> F:
    """Mark a plugin's `register_providers` function. Returns it unchanged.

    The marker documents intent; the loader finds the function by its name.
    """
    return fn


class Registry:
    """The providers every loaded plugin registered, by name. Immutable once loaded.

    Attributes:
        providers: provider name -> `Provider`.
        plugins: the names of the plugins that were loaded, in load order.
        origin: plugin name -> `builtin` (the roster) or `caller` (handed in through `plugins`).
    """

    def __init__(
        self, providers: Mapping[str, Provider], plugins: Iterable[str], origin: Mapping[str, str] | None = None
    ) -> None:
        self.providers: Mapping[str, Provider] = MappingProxyType(dict(providers))
        self.plugins: tuple[str, ...] = tuple(plugins)
        self.origin: Mapping[str, str] = MappingProxyType(dict(origin or {}))

    def get(self, name: str) -> Provider:
        """The provider called `name`.

        Raises:
            KeyError: no loaded plugin registered it.
        """
        try:
            return self.providers[name]
        except KeyError:
            raise KeyError(f"no provider {name!r}; loaded: {sorted(self.providers)}") from None


def _roster(pin: str | None) -> list[str]:
    if pin is None:
        return list(BUILTINS)
    wanted = {p.strip() for p in pin.split(",") if p.strip()}
    absent = sorted(wanted - set(BUILTINS))
    if absent:
        raise PluginLoadError(
            f"pinned but not in the roster (roster: {list(BUILTINS)})", plugin=",".join(absent), stage="pin"
        )
    return [name for name in BUILTINS if name in wanted]


def _import(name: str) -> object:
    try:
        return importlib.import_module(BUILTINS[name])
    except Exception as exc:
        raise PluginLoadError(f"{BUILTINS[name]} failed to import: {exc!r}", plugin=name, stage="import") from exc


def _hook(name: str, plugin: object) -> Callable[..., object]:
    fn = getattr(plugin, "register_providers", None)
    if not callable(fn):
        raise PluginLoadError("implements no register_providers hook", plugin=name, stage="pending")
    if inspect.iscoroutinefunction(fn) or inspect.isgeneratorfunction(fn) or inspect.isasyncgenfunction(fn):
        raise PluginLoadError("register_providers must be a plain function", plugin=name, stage="register")
    try:
        inspect.signature(fn).bind(register=None)
    except (TypeError, ValueError) as exc:
        raise PluginLoadError(
            f"register_providers cannot take `register`: {exc}", plugin=name, stage="register"
        ) from exc
    hook: Callable[..., object] = fn
    return hook


def load_registry(*, plugins: Iterable[tuple[str, object]] = (), pin: str | None = None) -> Registry:
    """Load the built-in roster, then the caller's plugins, and collect the providers they register.

    Args:
        plugins: the caller's own plugins as `(name, plugin)` pairs, loaded after the roster, in
            order. A provider from another distribution arrives here, imported by the host.
        pin: the roster names to load, comma-separated; None loads the whole roster, an empty
            string none of it.

    Returns:
        The providers by name, with the plugins in load order and their origins.

    Raises:
        PluginLoadError: a roster module failed to import, a plugin has no usable
            `register_providers` or its hook raised, a pinned name is not in the roster, two plugins
            share a name, a plugin registered something that is not a `Provider`, or two plugins
            registered one provider name.
    """
    order: list[tuple[str, str, object | None]] = [(name, _BUILTIN, None) for name in _roster(pin)]
    order += [(name, _CALLER, plugin) for name, plugin in plugins]
    providers: dict[str, Provider] = {}
    owner: dict[str, str] = {}
    origin: dict[str, str] = {}
    for name, source, given in order:
        if name in origin:
            raise PluginLoadError(f"a plugin named {name!r} is already loaded", plugin=name, stage="duplicate")
        hook = _hook(name, _import(name) if source == _BUILTIN else given)

        def register(provider: Provider, _plugin: str = name) -> None:
            if not isinstance(provider, Provider):
                raise PluginLoadError(f"registered {provider!r}, not a Provider", plugin=_plugin, stage="register")
            if provider.name in providers:
                raise PluginLoadError(
                    f"provider {provider.name!r} registered by both {owner[provider.name]!r} and {_plugin!r}",
                    plugin=_plugin,
                    stage="duplicate",
                )
            providers[provider.name] = provider
            owner[provider.name] = _plugin

        try:
            returned = hook(register=register)
        except PluginLoadError:
            raise
        except Exception as exc:
            raise PluginLoadError(f"register_providers raised {exc!r}", plugin=name, stage="hook") from exc
        if returned is not None:  # an awaitable or an iterator nothing runs would register nothing
            raise PluginLoadError(
                f"register_providers returned {type(returned).__name__}, not None", plugin=name, stage="register"
            )
        origin[name] = source
    log.info(
        "plugins_loaded group=%s plugins=%s",
        GROUP,
        ",".join(f"{n}({o})" for n, o in origin.items()),
        extra={"group": GROUP, "plugins": list(origin), "origin": dict(origin)},
    )
    return Registry(providers, origin, origin)
