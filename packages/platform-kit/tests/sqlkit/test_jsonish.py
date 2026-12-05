"""sqlkit.json_value and sqlkit.jsonable: a jsonb value read back, a python value made JSON-native."""

from __future__ import annotations

import datetime as dt
import decimal
import json
import math

from platform_kit.sqlkit import json_value, jsonable


def test_must_fire_json_value_decodes_text_a_codec_less_read_handed_back() -> None:
    """'[]' as TEXT is a truthy two-character string; decoded it is the empty list it stores."""
    assert json_value("[]") == []
    assert json_value('{"a": [1, 2]}') == {"a": [1, 2]}


def test_json_value_passes_decoded_values_and_none_through() -> None:
    v = {"a": 1}
    assert json_value(v) is v
    assert json_value(None) is None
    assert json_value([1]) == [1]


def test_jsonable_walks_and_converts_only_what_it_names() -> None:
    t = dt.datetime(2026, 8, 16, 14, 0, tzinfo=dt.UTC)
    got = jsonable(
        {"at": t, "d": t.date(), "tm": t.timetz(), "s": {3, 1, 2}, "tp": (1, t), "n": [frozenset({"b", "a"})]}
    )
    assert got == {
        "at": "2026-08-16T14:00:00+00:00",
        "d": "2026-08-16",
        "tm": "14:00:00+00:00",
        "s": [1, 2, 3],
        "tp": [1, "2026-08-16T14:00:00+00:00"],
        "n": [["a", "b"]],
    }
    json.dumps(got)


def test_jsonable_leaves_everything_else_untouched() -> None:
    d = decimal.Decimal("1.50")
    assert jsonable(d) is d
    assert math.isnan(jsonable(float("nan")))
    assert jsonable({1: "x"}) == {1: "x"}, "keys are the caller's"
    assert jsonable("s") == "s" and jsonable(None) is None
