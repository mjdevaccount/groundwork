"""configs: a pack-contributed content configuration loads with one call, and a bad one is LOUD.

The synthetic `house` domain stands in for a pack: its arguments arrive as a `content_config`
contribution in the mapping a host's `platform_kit.packs` report carries, keyed (kind, name).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest

from content_data.registry import configs
from content_data.registry.loader import ContentRegistryError
from content_data.registry.model import SourceBase
from content_data_tests.synthetic import domain
from content_data_tests.synthetic.report import report


@dataclass(frozen=True)
class HouseConfig:
    kind: str
    name: str
    content_yaml: Path
    source_model: type[SourceBase]  # the protocol's type: a host passes this straight to load_config
    builtins: tuple[tuple[str, object], ...]


def _house(name: str = "house", **over: object) -> HouseConfig:
    fields: dict[str, object] = {
        "kind": configs.KIND,
        "name": name,
        "content_yaml": domain.CONTENT_YAML,
        "source_model": domain.HouseSource,
        "builtins": domain.BUILTINS,
    }
    fields.update(over)
    return HouseConfig(**fields)


def _contrib(*things: object) -> dict[tuple[str, str], object]:
    return {(t.kind, t.name): t for t in things}


def test_a_contributed_config_loads_exactly_as_the_direct_call() -> None:
    cfg = configs.select(_contrib(_house()))
    got = configs.load_config(cfg, spec=domain.HouseSpec, pin="")
    want = domain.load()
    assert [s.id for s in got.specs] == [s.id for s in want.specs] and got.specs


def test_other_kinds_are_not_read() -> None:
    @dataclass(frozen=True)
    class Other:
        kind: str = "greeting"
        name: str = "hello"

    assert set(configs.configs(_contrib(_house(), Other()))) == {"house"}


def test_select_by_name_and_refuse_none_or_many() -> None:
    both = _contrib(_house("a"), _house("b"))
    assert configs.select(both, "b").name == "b"
    with pytest.raises(ContentRegistryError, match="exactly one"):
        configs.select(both)
    with pytest.raises(ContentRegistryError, match="exactly one"):
        configs.select({})
    with pytest.raises(ContentRegistryError, match="no pack contributes content_config 'c'"):
        configs.select(both, "c")


@pytest.mark.parametrize(
    ("over", "why"),
    [
        ({"content_yaml": Path("nope.yaml")}, "is not a file"),
        ({"source_model": dict}, "SourceBase subclass"),
        ({"content_yaml": None}, "content_yaml must be a path"),
        ({"builtins": None}, "builtins must be a sequence"),
        ({"builtins": "ab"}, "builtins must be a sequence"),
        ({"builtins": (("x",),)}, "builtins must be a sequence"),
    ],
)
def test_a_nonconforming_contribution_is_refused_by_name(over: dict[str, object], why: str) -> None:
    with pytest.raises(ContentRegistryError, match=f"content_config 'house': .*{why}"):
        configs.configs(_contrib(_house(**over)))


def test_a_contribution_missing_a_field_is_refused() -> None:
    @dataclass(frozen=True)
    class Half:
        kind: str = configs.KIND
        name: str = "half"

    with pytest.raises(ContentRegistryError, match=r"lacks \['content_yaml', 'source_model', 'builtins'\]"):
        configs.configs(_contrib(Half()))


def test_a_refusal_names_the_pack_that_sent_it() -> None:
    bad = _contrib(_house(builtins=None))
    with pytest.raises(ContentRegistryError, match=r"content_config 'house' \(pack 'acme'\): builtins"):
        configs.select(report(bad, "acme"))


def test_a_report_is_held_by_the_contract_and_a_pack_not_pinning_content_is_refused() -> None:
    """The pin check cannot be skipped by selecting: a REPORT runs `contract.check`, which reads
    each pack's pins; a bare mapping is the host's own configs and has none to read."""
    house = _contrib(_house())
    assert configs.select(report(house, "acme")).name == "house"
    assert set(configs.configs(report(house, "acme"))) == {"house"}
    with pytest.raises(ContentRegistryError, match="pins no 'content' contract"):
        configs.select(report(house, "acme", pin=None))
    assert configs.select(house).name == "house"  # in-process, not a pack's


def test_load_config_takes_a_path_override_and_prediscovered_plugins(tmp_path: Path) -> None:
    from content_data.registry import plugins as _plugins

    copy = tmp_path / "copy.yaml"
    copy.write_bytes(domain.CONTENT_YAML.read_bytes())
    found = _plugins.discover("", builtins=domain.BUILTINS)
    got = configs.load_config(_house(content_yaml=Path("unused")), spec=domain.HouseSpec, path=copy, plugins=found)
    assert [s.id for s in got.specs] == [s.id for s in domain.load().specs] and got.specs
