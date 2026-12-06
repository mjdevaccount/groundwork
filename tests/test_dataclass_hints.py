"""Every dataclass in every package resolves its annotations at runtime.

A field annotation imported only under `TYPE_CHECKING` leaves a dataclass whose
`typing.get_type_hints` raises `NameError`. That breaks every runtime reader of the annotations
(pydantic's `TypeAdapter`, serialisers, `dataclasses` introspection) while mypy and pyright stay
green. Ruff's TC004, with `runtime-evaluated-decorators = ["dataclasses.dataclass"]` in the root
`pyproject.toml`, is the write-time half; this is the runtime half, and it also sees a dataclass
ruff cannot (a decorator alias, a field type reached through a re-export).

A module whose import needs an extra this environment lacks is skipped by name, never silently.
"""

from __future__ import annotations

import dataclasses
import importlib
import inspect
import pkgutil
import typing

import pytest

PACKAGES = (
    "primitives_kit",
    "platform_kit",
    "pack_contracts",
    "honesty_stats",
    "learn_kit",
    "market_ports",
    "content_data",
    "mcp_catalog",
    "host_kit",
    "serve_profiles",
    "pr_events",
)

#: `module.Class` -> why its annotations cannot resolve at runtime. Shrink-only.
EXEMPT = {
    # `spec: AgentSpec` is pydantic-ai's, the `[evals]` extra's library; the core may not import it.
    "content_data.registry.packs.ContentPack": "the [evals] extra's AgentSpec",
}


def _modules() -> list[str]:
    out: list[str] = []
    for top in PACKAGES:
        pkg = importlib.import_module(top)
        out += [top] + [m.name for m in pkgutil.walk_packages(pkg.__path__, top + ".")]
    return out


@pytest.mark.parametrize("name", _modules())
def test_dataclass_annotations_resolve(name: str) -> None:
    try:
        mod = importlib.import_module(name)
    except ImportError as exc:
        pytest.skip(f"{name}: {exc}")
    broken = []
    for attr, obj in vars(mod).items():
        if not (inspect.isclass(obj) and dataclasses.is_dataclass(obj) and obj.__module__ == name):
            continue
        key = f"{name}.{attr}"
        try:
            typing.get_type_hints(obj)
        except NameError as exc:
            if key not in EXEMPT:
                broken.append(f"{key}: {exc}")
    assert not broken, broken


def test_every_exemption_still_fails() -> None:
    """An exemption whose class now resolves (or is gone) is deleted, so the list only shrinks."""
    for key in EXEMPT:
        mod_name, attr = key.rsplit(".", 1)
        cls = getattr(importlib.import_module(mod_name), attr)
        with pytest.raises(NameError):
            typing.get_type_hints(cls)
