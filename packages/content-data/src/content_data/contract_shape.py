"""A content-contract kind's SHAPE as plain data: what the ledger records and the evolution rule reads.

A kind's shape is a runtime-checkable Protocol or a frozen dataclass value type. Its surface records:

- `class`: the type's identity, `module.qualname` (a private submodule segment dropped, so
  `pathlib._local.Path` is `pathlib.Path` on every Python the package supports): swapping a kind
  to another class of the same fields is a change;
- a Protocol: its members, by `pack_contracts.surface.protocol_surface`;
- a value type: `frozen` and `eq`, then its fields IN ORDER (a dataclass is positional: a reorder
  breaks `SourceKind("m", Attrs, "api")`), each with its resolved annotation
  (`typing.get_type_hints`, every class by its qualified name, never the source text), `init`,
  `kw_only`, and whether it is required; a defaulted field's `default` is the `repr` of the
  default, or of what its `default_factory` returns (a factory's name says nothing: every lambda
  is `<lambda>`). A default must be a STABLE LITERAL (None, bool, int, float, str, a tuple of
  them, or an EMPTY dict or list from a `default_factory`): any other repr can differ by platform
  (`WindowsPath` / `PosixPath`), process (an address) or hash seed (a set), and a ledger that
  holds on one OS and fails on another holds nothing.

The rule (`shape_errors`): a minor may only APPEND defaulted fields to a value type. Everything
else that moved -- the class, `frozen`, a field's name, position, annotation, `kw_only` or default,
a Protocol member -- is a MAJOR.

LIBRARIES CHECKED: `pack_contracts.surface.protocol_surface` records a Protocol and is used as is;
it has no value-type surface. `dataclasses.fields` + `typing.get_type_hints` are the reflection;
`typing`'s own `repr` qualifies generics but prints a bare class as `<class '...'>` with its private
module, so `type_name` renders both one way. A second further contract that needs value kinds is the
cue to promote this module to pack-contracts.
"""

from __future__ import annotations

import dataclasses
import types
import typing
from typing import TYPE_CHECKING, Any

from pack_contracts.surface import protocol_surface

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = ["shape_errors", "shape_surface", "type_name"]


def _qualified(cls: type) -> str:
    if cls.__module__ == "builtins":
        return cls.__qualname__
    public = []
    for seg in cls.__module__.split("."):
        if seg.startswith("_"):
            break
        public.append(seg)
    return ".".join([*public, cls.__qualname__])


def type_name(tp: object) -> str:
    """`tp` as stable text: a class by its public qualified name, a generic as origin[args], a union
    as `a | b`. `typing.Any` and other typing specials by their own repr (`typing.Any`)."""
    if tp is type(None) or tp is Ellipsis:
        return "None" if tp is type(None) else "..."
    if isinstance(tp, list):  # Callable's parameter list
        return "[" + ", ".join(type_name(a) for a in tp) + "]"
    origin = typing.get_origin(tp)
    if origin is types.UnionType or origin is typing.Union:
        return " | ".join(type_name(a) for a in typing.get_args(tp))
    if origin is not None:
        return f"{type_name(origin)}[{', '.join(type_name(a) for a in typing.get_args(tp))}]"
    if isinstance(tp, type):
        return _qualified(tp)
    return repr(tp)


_LITERALS = (type(None), bool, int, float, str)


def _stable(value: object) -> bool:
    if isinstance(value, tuple):
        return all(_stable(v) for v in value)
    if type(value) in (dict, list):  # a factory's EMPTY container: `{}` / `[]` on every platform
        return not value
    return type(value) in _LITERALS


def _default(shape: type, f: dataclasses.Field[Any]) -> str | None:
    if f.default is not dataclasses.MISSING:
        value: object = f.default
    elif f.default_factory is not dataclasses.MISSING:
        value = f.default_factory()
    else:
        return None
    if not _stable(value):
        raise ValueError(
            f"{_qualified(shape)}.{f.name}: default {value!r} is not a stable literal "
            "(None, bool, int, float, str, a tuple of them, or an empty dict or list); "
            "its repr would not hold across platforms"
        )
    return repr(value)


def _value_surface(shape: type) -> dict[str, Any]:
    hints = typing.get_type_hints(shape)
    fields: list[dict[str, Any]] = []
    for f in dataclasses.fields(shape):
        default = _default(shape, f)
        entry: dict[str, Any] = {
            "name": f.name,
            "annotation": type_name(hints[f.name]),
            "init": f.init,
            "kw_only": bool(f.kw_only),
            "required": default is None,
        }
        if default is not None:
            entry["default"] = default
        fields.append(entry)
    params = getattr(shape, "__dataclass_params__")  # noqa: B009 -- no public accessor
    return {"frozen": bool(params.frozen), "eq": bool(params.eq), "fields": fields}


def shape_surface(shape: type) -> dict[str, Any]:
    """`shape`'s surface: `class`, then `value` (a dataclass) or `protocol` (anything else)."""
    if dataclasses.is_dataclass(shape):
        return {"class": _qualified(shape), "value": _value_surface(shape)}
    return {"class": _qualified(shape), "protocol": protocol_surface(shape)[shape.__name__]}


def shape_errors(kind: str, was: Mapping[str, Any], now: Mapping[str, Any]) -> list[str]:
    """Why `now` is not a minor evolution of `was` (kind `kind`'s shape); empty when it is."""
    if set(was) != set(now):
        return [f"kind {kind!r}: its shape changed between a Protocol and a value type"]
    errors: list[str] = []
    if was["class"] != now["class"]:
        errors.append(f"kind {kind!r}: its class changed {was['class']} -> {now['class']}")
    if "protocol" in was:
        if was["protocol"] != now["protocol"]:
            errors.append(f"kind {kind!r}: a Protocol member was added, removed or changed")
        return errors
    old, new = was["value"], now["value"]
    errors += [
        f"kind {kind!r}: {flag} changed {old[flag]} -> {new[flag]}"
        for flag in ("frozen", "eq")
        if old[flag] != new[flag]
    ]
    old_f, new_f = old["fields"], new["fields"]
    for i, f in enumerate(old_f):
        if i >= len(new_f) or new_f[i] != f:
            errors.append(f"kind {kind!r}: field {f['name']!r} (position {i}) was removed, moved or changed")
    added = [f["name"] for f in new_f[len(old_f) :] if f["required"]]
    if added:
        errors.append(f"kind {kind!r}: new required fields {added} (a minor appends only defaulted ones)")
    return errors
