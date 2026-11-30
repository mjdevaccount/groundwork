"""The core content API: host rows map into the models, a pack path extends the API and never
redefines a core one, and the committed fragment is the live one. Each is proven both ways."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from content_data import api
from content_data.publishers import Publisher, owner_of

T = datetime(2026, 1, 2, 15, 0, tzinfo=UTC)


def _claim(**kw: object) -> dict[str, object]:
    row: dict[str, object] = {"claim_id": 7, "symbol": "ABC", "kind": "level", "subkind": "support",
                              "statement": "a statement", "value": 1.5, "asserted_by": "pub.author.1d",
                              "asserted_at": T, "host_only_column": "dropped"}  # fmt: skip
    return row | kw


def test_a_host_row_maps_in_and_its_extra_columns_never_reach_the_wire() -> None:
    c = api.ClaimRead.model_validate(_claim())
    assert c.subject == "ABC" and c.asserted_by == "pub.author.1d"
    body = c.model_dump(mode="json")
    assert "host_only_column" not in body and "symbol" not in body and body["subject"] == "ABC"
    # `subject` itself is read too, so a host with generic column names maps in unchanged
    assert api.ClaimRead.model_validate(_claim(subject="XYZ") | {"symbol": None}).subject == "XYZ"


def test_a_row_missing_a_required_field_is_refused() -> None:
    row = _claim()
    del row["asserted_at"]
    with pytest.raises(ValidationError, match="asserted_at"):
        api.ClaimRead.model_validate(row)


def test_claims_by_subject_nests_every_read() -> None:
    body = api.ClaimsBySubject.model_validate({
        "symbol": "ABC", "n": 1, "claims": [_claim()], "window_days": 30,
        "contradictions": [{"a_id": 1, "b_id": 2, "kind": "level", "a_by": "p.a", "b_by": "p.b"}],
        "track_record": [{"asserted_by": "p.a", "kind": "level", "window_days": 30, "n_resolved": 4}],
    })  # fmt: skip
    assert body.subject == "ABC" and body.claims[0].claim_id == 7 and body.track_record[0].n_resolved == 4


def test_voices_carry_the_owning_publishers_branding() -> None:
    pubs = [Publisher("pub", "pub", "root", {}, {"label": "A Publisher"})]
    voices = [api.VoiceRead(voice=v, publisher=(o.name if (o := owner_of(pubs, v)) else None),
                            branding=dict(o.branding) if o else {}) for v in ("pub.a.1d", "other.b")]  # fmt: skip
    assert voices[0].publisher == "pub" and voices[0].branding == {"label": "A Publisher"}
    assert voices[1].publisher is None and voices[1].branding == {}


def test_loop_state_reads_the_hosts_loop_row() -> None:
    row = {"id": "l1", "title": "A loop", "domain": "d", "status": "closed", "state": "flowing",
           "counts": {"predict": 3, "resolve": None}, "runs": {"predict": {"state": "ok"}, "resolve": None},
           "window_h": 24.0, "cadence_h": None, "notes": "",
           "slots": {"predict": {"where": "x", "table": "t", "ts_col": "ts"}, "score": None}}  # fmt: skip
    loops = api.Loops.model_validate({"n": 1, "verdict": "ok", "stalled": [], "idle": [], "half": [], "loops": [row]})
    assert loops.loops[0].slots["score"] is None and loops.loops[0].counts["resolve"] is None
    # `runs` is per stage (a host's last scheduled run, or None): the shape the live registry reports
    assert loops.loops[0].runs == {"predict": {"state": "ok"}, "resolve": None}


def test_a_pack_path_that_extends_the_api_is_held() -> None:
    assert api.path_collisions({"p1": ["/content/p1/levels/{subject}", "/p1/top"], "p2": ["/p2/top"]}) == []


def test_a_pack_path_that_redefines_a_core_path_is_refused_parameter_names_aside() -> None:
    errors = api.path_collisions({"p1": ["/content/claims/{sym}"]})
    assert errors == ["pack 'p1': /content/claims/{sym} redefines a core path"]


def test_two_packs_on_one_path_are_refused() -> None:
    assert api.path_collisions({"a": ["/x/{s}"], "b": ["/x/{t}"]}) == ["pack 'b': /x/{t} redefines a path of pack 'a'"]


def test_the_prefix_moves_every_core_path() -> None:
    assert api.core_paths("/api/") == tuple("/api" + p for p in api.CORE_PATHS)
    assert api.path_collisions({"p": ["/content/voices"]}, prefix="/api") == []
    assert api.path_collisions({"p": ["/api/voices"]}, prefix="/api") != []


def test_the_fragment_covers_every_core_path_with_a_resolvable_schema() -> None:
    frag = api.openapi_fragment()
    assert sorted(frag["paths"]) == sorted(api.core_paths())
    schemas = frag["components"]["schemas"]
    refs = [op["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
            for item in frag["paths"].values() for op in item.values()]  # fmt: skip
    assert all(r.rsplit("/", 1)[1] in schemas for r in refs)
    assert frag["paths"]["/content/claims/{subject}"]["get"]["parameters"][0] == {
        "name": "subject",
        "in": "path",
        "required": True,
        "schema": {"type": "string"},
    }
    # the serialized name is the generic one: the alias reads `symbol`, the wire says `subject`
    assert "subject" in schemas["ClaimRead"]["properties"] and "symbol" not in schemas["ClaimRead"]["properties"]


def test_the_committed_fragment_is_the_live_one() -> None:
    committed = json.loads(api.SNAPSHOT.read_text(encoding="utf-8"))
    assert committed == api.openapi_fragment(version="snapshot"), "regenerate: python -m content_data.api --write"
