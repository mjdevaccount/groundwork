"""A kind's shape as ledger data: classes by their public qualified names, fields in order with
`kw_only` and a factory's VALUE, and the rule that a minor only appends defaulted fields."""

from __future__ import annotations

import typing
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Protocol, Union

import pytest

from content_data.contract_shape import shape_errors, shape_surface, type_name


@pytest.mark.parametrize(
    ("tp", "text"),
    [
        (int, "int"),
        (Path, "pathlib.Path"),  # pathlib._local.Path on 3.13+: the private segment is dropped
        (type(None), "None"),
        (Any, "typing.Any"),
        (int | None, "int | None"),
        (Optional[str], "str | None"),  # noqa: UP045 -- the typing.Union form, on purpose
        (Union[int, str], "int | str"),  # noqa: UP007 -- the typing.Union form, on purpose
        (list[Path], "list[pathlib.Path]"),
        (Callable[..., Any], "collections.abc.Callable[..., typing.Any]"),
        (Callable[[int, str], None], "collections.abc.Callable[[int, str], None]"),
        (typing.Literal["a"], "typing.Literal['a']"),
    ],
)
def test_type_name_is_stable_qualified_text(tp: object, text: str) -> None:
    assert type_name(tp) == text


@dataclass(frozen=True)
class _Value:
    name: str
    tags: tuple[str, ...] = field(default_factory=tuple)
    root: Path = Path("/r")
    late: int = field(default=0, kw_only=True)


class _Proto(Protocol):
    @property
    def name(self) -> str: ...


def test_a_value_shape_records_class_frozen_and_ordered_fields() -> None:
    got = shape_surface(_Value)
    assert got["class"] == f"{__name__}._Value"
    assert got["value"]["frozen"] is True
    assert [
        (f["name"], f["annotation"], f["kw_only"], f["required"], f.get("default")) for f in got["value"]["fields"]
    ] == [
        ("name", "str", False, True, None),
        ("tags", "tuple[str, ...]", False, False, "()"),  # the factory's value, not its name
        ("root", "pathlib.Path", False, False, repr(Path("/r"))),
        ("late", "int", True, False, "0"),
    ]


def test_a_protocol_shape_records_class_and_members() -> None:
    assert shape_surface(_Proto) == {"class": f"{__name__}._Proto", "protocol": {"name": "property -> str"}}


def test_the_rule_on_shapes() -> None:
    value, proto = shape_surface(_Value), shape_surface(_Proto)
    assert shape_errors("k", value, value) == []
    assert shape_errors("k", proto, proto) == []
    assert shape_errors("k", value, proto) == ["kind 'k': its shape changed between a Protocol and a value type"]
    moved = proto | {"class": "x.Other"}
    assert shape_errors("k", proto, moved) == ["kind 'k': its class changed " + proto["class"] + " -> x.Other"]


def test_a_private_module_segment_and_what_follows_it_are_dropped() -> None:
    hidden = type("Hidden", (), {"__module__": "pkg._impl.deep"})
    assert type_name(hidden) == "pkg.Hidden"
