"""Every public dataclass resolves its annotations at runtime.

An import moved under `TYPE_CHECKING` leaves a dataclass whose `typing.get_type_hints` raises
`NameError`, which breaks every runtime reader of the annotations (pydantic's `TypeAdapter`,
serialisers, `dataclasses` introspection) while the type checkers stay green.
"""

from __future__ import annotations

import dataclasses
import importlib
import inspect
import pkgutil
import typing

import pytest

import learn_kit


def _modules() -> list[str]:
    return [m.name for m in pkgutil.walk_packages(learn_kit.__path__, "learn_kit.")]


@pytest.mark.parametrize("name", _modules())
def test_dataclass_annotations_resolve(name: str) -> None:
    try:
        mod = importlib.import_module(name)
    except ImportError:
        pytest.skip(f"{name}: its extra is not installed")
    found = [
        obj
        for obj in vars(mod).values()
        if inspect.isclass(obj) and dataclasses.is_dataclass(obj) and obj.__module__ == name
    ]
    for cls in found:
        typing.get_type_hints(cls)


def test_the_walk_sees_the_dataclasses() -> None:
    assert "learn_kit._types" in _modules()
    assert "learn_kit.forecast._types" in _modules()
