"""content_data.golden (content 1.4): the golden hand-off a PromptPacks contribution carries."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from content_data import golden
from content_data.contract import CONTENT_CONTRACT, CONTRACT_ID, check
from content_data.golden import Golden, GoldenOverlap, golden_errors, golden_index
from content_data.registry import plugins
from content_data.registry.loader import ContentRegistryError
from content_data_tests.synthetic.report import Report, report


def _out(_item: Any) -> type:
    return dict


def _prep(item: Any) -> dict[str, Any]:
    return {**item, "user": "u"}


def _grader(_row: Any) -> float:
    return 1.0


def _root(tmp_path: Path, *ids: str) -> Path:
    for pid in ids:
        (tmp_path / pid).mkdir(parents=True)
        (tmp_path / pid / "pack.yaml").write_text("id: x\n", encoding="utf-8")
    return tmp_path


def test_a_golden_entry_needs_only_its_output() -> None:
    g = Golden(_out)
    assert (g.prepare, g.extra, g.role) == (None, None, None)
    assert golden_errors({"notes.summary": g}) == []
    assert golden_errors(None) == []  # the default: the manifests say it all
    assert plugins.PromptPacks("house", Path("/x")).golden is None


@pytest.mark.parametrize(
    ("value", "needle"),
    [
        ([], "golden must be a mapping"),
        ({"": Golden(_out)}, "golden key '' is not a pack id"),
        ({"a.b": object()}, "golden['a.b'] is a object, not a Golden"),
        ({"a.b": Golden("not callable")}, "golden['a.b'].output is not callable"),
        ({"a.b": Golden(_out, prepare=1)}, "golden['a.b'].prepare is neither None nor callable"),
        ({"a.b": Golden(_out, role="r")}, "golden['a.b'].role is neither None nor callable"),
        ({"a.b": Golden(_out, extra=[1])}, "golden['a.b'].extra is neither None nor a mapping"),
        ({"a.b": Golden(_out, extra={"g": 3})}, "golden['a.b'].extra['g'] is not a callable grader"),  # type: ignore[dict-item]
    ],
    ids=["not-mapping", "empty-id", "not-golden", "output", "prepare", "role", "extra-type", "extra-grader"],
)
def test_golden_errors_names_each_broken_slot(value: Any, needle: str) -> None:
    assert any(needle in e for e in golden_errors(value)), golden_errors(value)


def test_golden_index_joins_contributions_and_refuses_a_pack_claimed_twice() -> None:
    a, b = Golden(_out), Golden(_out, prepare=_prep, extra={"g": _grader})
    one = plugins.PromptPacks("one", Path("/a"), golden={"x.levels": a})
    two = plugins.PromptPacks("two", Path("/b"), golden={"x.axes": b})
    none = plugins.PromptPacks("three", Path("/c"))
    assert golden_index([one, two, none]) == {"x.levels": a, "x.axes": b}
    clash = plugins.PromptPacks("two", Path("/b"), golden={"x.levels": b})
    with pytest.raises(GoldenOverlap, match=re.escape("pack 'x.levels' has golden entries from both 'one' and 'two'")):
        golden_index([one, clash])


def test_check_holds_a_golden_entry_to_a_pack_the_root_ships(tmp_path: Path) -> None:
    root = _root(tmp_path, "x.levels")
    ok = plugins.PromptPacks("house", root, golden={"x.levels": Golden(_out, prepare=_prep)})
    assert check(report({(plugins.PROMPT_PACKS, "house"): ok}))[plugins.PROMPT_PACKS] == {"house": ok}
    ghost = plugins.PromptPacks("house", root, golden={"x.ghost": Golden(_out)})
    with pytest.raises(ContentRegistryError, match=r"golden names pack 'x\.ghost', which .* does not ship"):
        check(report({(plugins.PROMPT_PACKS, "house"): ghost}))
    broken = plugins.PromptPacks("house", root, golden={"x.levels": Golden("nope")})
    needle = r"content_prompt_packs/house \(pack 'house-pack'\): .*output is not callable"
    with pytest.raises(ContentRegistryError, match=needle):
        check(report({(plugins.PROMPT_PACKS, "house"): broken}))


def test_check_refuses_one_pack_id_with_golden_entries_from_two_packs(tmp_path: Path) -> None:
    ra, rb = _root(tmp_path / "a", "x.levels"), _root(tmp_path / "b", "x.levels")
    ka, kb = (plugins.PROMPT_PACKS, "a"), (plugins.PROMPT_PACKS, "b")
    pin = {CONTRACT_ID: CONTENT_CONTRACT}
    two = Report(
        {ka: plugins.PromptPacks("a", ra, golden={"x.levels": Golden(_out)}),
         kb: plugins.PromptPacks("b", rb, golden={"x.levels": Golden(_out)})},
        {ka: "radar", kb: "tear"},
        {"radar": pin, "tear": pin},
    )  # fmt: skip
    with pytest.raises(ContentRegistryError, match=re.escape("content_prompt_packs (packs ['radar', 'tear'])")):
        check(two)


def test_the_module_says_what_it_exports() -> None:
    assert set(golden.__all__) == {"Golden", "GoldenOverlap", "golden_errors", "golden_index"}
