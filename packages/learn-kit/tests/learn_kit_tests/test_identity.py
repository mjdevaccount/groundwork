"""identity: the same test hashes the same; prose and formatting never mint a new one."""

from __future__ import annotations

import hashlib
import json

from learn_kit import identity as ident


def test_normalize() -> None:
    assert ident.normalize(None) == ""
    assert ident.normalize("  Mean   Return\n") == "mean return"
    assert ident.normalize(["A ", ("b", None), 3]) == "a|b||3"


def test_a_set_normalizes_in_sorted_order() -> None:
    assert ident.normalize({"Pear", "apple", "fig"}) == "apple|fig|pear"
    assert ident.normalize(frozenset({"b", "A"})) == "a|b"


def test_formatting_and_order_do_not_change_the_identity() -> None:
    a = ident.fingerprint({"analysis": "Two-sample t", "conditions": ["x > 0", "y"]}, required=("analysis",))
    b = ident.fingerprint({"conditions": ("X  > 0", "Y"), "analysis": "two-sample   T"}, required=("analysis",))
    assert a == b
    assert a is not None
    assert len(a) == 64


def test_a_different_field_is_a_different_test() -> None:
    assert ident.fingerprint({"analysis": "t"}) != ident.fingerprint({"analysis": "u"})


def test_a_blank_required_field_has_no_identity() -> None:
    assert ident.fingerprint({"analysis": "  "}, required=("analysis",)) is None
    assert ident.fingerprint({"other": "x"}, required=("analysis",)) is None
    assert ident.fingerprint({}) is not None


def test_the_digest_is_sha256_over_compact_sorted_json() -> None:
    blob = json.dumps({"a": "x y", "b": ""}, sort_keys=True, separators=(",", ":"))
    assert ident.fingerprint({"b": None, "a": "X  y"}) == hashlib.sha256(blob.encode()).hexdigest()
