"""The conformance kit over a synthetic domain: the kit passes on a domain composed from this
package alone. And proven the other way: each finding the kit exists to
make is planted and seen, so a kit that silently passes everything would fail here.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml

from content_data.registry.loader import ContentRegistryError
from content_data.testing import assert_conformant, conformance
from content_data_tests.synthetic import domain


def _scratch(tmp: Path, edit=None) -> tuple[Path, Path]:
    """A copy of the synthetic registry + fixtures under tmp, the YAML optionally edited."""
    fx = tmp / "fixtures"
    shutil.copytree(domain.FIXTURES, fx)
    data = yaml.safe_load(domain.CONTENT_YAML.read_text(encoding="utf-8"))
    if edit:
        edit(data)
    p = tmp / "content.yaml"
    p.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return p, fx


def test_the_synthetic_domain_conforms() -> None:
    loaded = domain.load()
    assert [e.id for e in loaded.entries] == ["meter_kwh", "notices"]
    assert loaded.entry("meter_kwh").room == "kitchen"  # the domain's own field survived the core
    assert {s.id: s.transport for s in loaded.specs} == {"meter_kwh": "api", "notices": "api"}
    assert_conformant(loaded, domain.FIXTURES)


def test_a_source_nothing_can_call_stale_is_a_finding(tmp_path: Path) -> None:
    def drop(d):
        d["sources"][1].pop("heartbeat")

    p, fx = _scratch(tmp_path, drop)
    found = conformance(domain.load(p), fx)
    assert found == ["notices: no freshness probe, heartbeat or watched_by -- nothing outside it can call it stale"]


def test_a_missing_or_real_fixture_is_a_finding(tmp_path: Path) -> None:
    p, fx = _scratch(tmp_path)
    shutil.rmtree(fx / "notices")
    (fx / "meter_kwh" / "readings.json").write_text(
        json.dumps([{"reading_id": "r1", "read_at": "2026-11-13T08:00:00+00:00", "value": 2}]), encoding="utf-8"
    )
    found = conformance(domain.load(p), fx)
    assert any(f.startswith("meter_kwh: readings.json: a fixture must be SYNTHETIC") for f in found), found
    assert any(f.startswith("notices: no recorded raw input") for f in found), found


def test_a_normalizer_that_breaks_on_its_fixture_is_a_finding(tmp_path: Path) -> None:
    p, fx = _scratch(tmp_path)
    (fx / "meter_kwh" / "readings.json").write_text(
        '[{"note": "SYNTHETIC but no reading_id", "read_at": "2026-11-13T08:00:00+00:00", "value": 1}]',
        encoding="utf-8",
    )
    found = conformance(domain.load(p), fx)
    assert found == ["meter_kwh: readings.json: normalize raised KeyError: 'reading_id'"]


def test_an_orphan_fixture_directory_is_a_finding(tmp_path: Path) -> None:
    p, fx = _scratch(tmp_path)
    (fx / "gone").mkdir()
    assert conformance(domain.load(p), fx) == ["gone: a fixture directory for a source the registry does not declare"]


def test_assert_conformant_names_every_finding(tmp_path: Path) -> None:
    p, fx = _scratch(tmp_path)
    shutil.rmtree(fx / "notices")
    (fx / "gone").mkdir()
    with pytest.raises(AssertionError, match="2 conformance finding"):
        assert_conformant(domain.load(p), fx)


def test_the_domain_model_refuses_an_unknown_field(tmp_path: Path) -> None:
    """Boot, not the kit, refuses a typo -- extra="forbid" all the way down, on the DOMAIN's model."""

    def typo(d):
        d["sources"][0]["rooom"] = "kitchen"

    p, _ = _scratch(tmp_path, typo)
    with pytest.raises(ContentRegistryError, match="rooom"):
        domain.load(p)
