"""The YAML reader behind `sql.check` (the [windmill] extra: pyyaml). JSON needs only the stdlib,
so `sql` reaches this module inside a function and a bare checkout still renders and checks JSON."""

from __future__ import annotations

from typing import Any

import yaml

from .sql import SqlError, Strings, _seen, is_key

_STR = "tag:yaml.org,2002:str"
#: YAML 1.1 line breaks a YAML 1.2 reader keeps as characters, and a BOM past the start (libyaml
#: skips it at a line start, the pure-Python reader keeps it in the key)
_YAML_AMBIGUOUS = {"\x85": "a NEL", "\u2028": "an LS", "\u2029": "a PS", "\ufeff": "a BOM"}


def yaml_strings(text: str, key: str) -> Strings:
    """Every scalar's text in ONE plain YAML document, read off PyYAML's own event stream and node
    graph. What a plain queries file never needs is refused, because the consumer's YAML library
    and this check could then read the file differently: anchors and aliases (one value in two
    places), explicit tags (`!!omap`, `!!set`, `!!binary` build values a walk does not see),
    merge keys, several documents (a consumer may read only the first), keys that are not
    strings (`1` and `0x1` load as one key), keys equal once case-folded, YAML 1.1-only line
    breaks (NEL, LS, PS) and a BOM past the start."""
    for ch, name in _YAML_AMBIGUOUS.items():
        at = text.find(ch, 1 if ch == "\ufeff" else 0)
        if at >= 0:
            raise SqlError(f"{name} at offset {at}: YAML 1.1 and 1.2 readers disagree on it")
    try:
        docs = 0
        for ev in yaml.parse(text, Loader=yaml.SafeLoader):
            if isinstance(ev, yaml.AliasEvent) or getattr(ev, "anchor", None) is not None:
                raise SqlError("an anchor or alias: write each vendored query out in full")
            explicit = getattr(ev, "tag", None)
            if explicit is not None:
                raise SqlError(f"an explicit tag {explicit!r}: a queries file is plain YAML")
            docs += isinstance(ev, yaml.DocumentStartEvent)
        if docs > 1:
            raise SqlError(f"{docs} YAML documents in one file: a consumer may read only the first")
        root = yaml.compose(text, Loader=yaml.SafeLoader)
    except RecursionError:
        raise SqlError("YAML nested too deep to check") from None
    except yaml.YAMLError as exc:
        raise SqlError(f"not valid YAML: {exc}") from None
    return _yaml_walk(root, key)


def _yaml_walk(root: Any, key: str) -> Strings:
    out: Strings = []
    stack: list[tuple[Any, bool]] = [(root, False)] if root is not None else []
    while stack:
        node, under = stack.pop()
        if isinstance(node, yaml.ScalarNode):
            out.append((under, node.value))
        elif isinstance(node, yaml.MappingNode):
            for k, _ in node.value:
                if not isinstance(k, yaml.ScalarNode) or k.tag != _STR:  # a merge key (<<) too
                    raise SqlError(f"a key that is not a string ({k.tag}): readers resolve those differently")
            _seen([k.value for k, _ in node.value])
            for k, v in node.value:
                hit = is_key(k.value, key) and isinstance(v, yaml.ScalarNode)
                stack += [(k, False), (v, hit)]
        elif isinstance(node, yaml.SequenceNode):
            stack += [(v, False) for v in node.value]
        else:  # pragma: no cover - PyYAML builds only these three
            raise SqlError(f"a {type(node).__name__}: not a plain YAML document")
    return out
