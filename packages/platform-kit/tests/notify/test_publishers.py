"""The sender registry: validation both ways, its agreement with the policy's exemptions, the path."""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest

from platform_kit.notify import policy as pol
from platform_kit.notify import publishers as pubs

from .files import POLICY, PUBLISHERS

RAW = json.loads(PUBLISHERS.read_text(encoding="utf-8"))
PARSED_POLICY = pol.load(POLICY)


def _sender(raw: dict[str, Any], name: str) -> dict[str, Any]:
    return next(s for s in raw["senders"] if s["name"] == name)


def test_the_fixture_registry_parses_and_covers_every_policy_exemption():
    senders = pubs.load(PUBLISHERS)
    assert pubs.policy_findings(senders, PARSED_POLICY) == []
    assert {s.name for s in senders} >= {"shell-library", "service-client", "alertmanager"}
    am = next(s for s in senders if s.name == "alertmanager")
    assert am.mode == "counted" and am.counted_by and am.publishers == frozenset({"alertmanager"})
    assert am.where == ("alertmanager/alertmanager.yml",) and am.owed == ""


def test_an_exemption_with_no_declaring_sender_fires():
    edited = copy.deepcopy(RAW)
    _sender(edited, "service-client")["publishers"] = ["service"]
    found = pubs.policy_findings(pubs.parse(edited), PARSED_POLICY)
    assert found == [
        "policy exempts publisher 'high-volume-feed' from the cap, but no sender in the registry declares it"
    ]


def test_the_fixture_has_no_uncounted_sender():
    assert pubs.uncounted(pubs.load(PUBLISHERS)) == []


@pytest.mark.parametrize(
    ("name", "key", "value", "match"),
    [
        ("gatus", "counted_by", None, "counted_by"),  # counted must say by what
        ("alertmanager", "counted_by", "  ", "counted_by"),
        ("shell-library", "owed", "something", "owed"),  # a closed gap carries no debt
        ("shell-library", "route", "carrier-pigeon", "route"),
        ("shell-library", "mode", "trusted", "mode"),
        ("shell-library", "why", "", "why"),
        ("shell-library", "repo", None, "repo"),
        ("shell-library", "where", [], "where"),
        ("shell-library", "where", ["ok", ""], "where"),
        ("shell-library", "publishers", ["../x"], "publishers"),
        ("shell-library", "publishers", "pager-heartbeat", "publishers"),
        ("shell-library", "name", "Shell Library", "name"),
        ("shell-library", "name", None, "name"),
    ],
)
def test_a_bad_entry_is_refused(name, key, value, match):
    edited = copy.deepcopy(RAW)
    entry = _sender(edited, name)
    if value is None:
        del entry[key]
    else:
        entry[key] = value
    with pytest.raises(ValueError, match=match):
        pubs.parse(edited)


def test_an_unknown_schema_is_refused():
    with pytest.raises(ValueError, match="schema None"):
        pubs.parse({"senders": []})


def test_a_duplicate_sender_or_publisher_is_refused():
    edited = copy.deepcopy(RAW)
    edited["senders"].append(copy.deepcopy(_sender(edited, "gatus")))
    with pytest.raises(ValueError, match="twice"):
        pubs.parse(edited)
    edited = copy.deepcopy(RAW)
    _sender(edited, "alertmanager")["publishers"] = ["alertmanager", "service"]
    with pytest.raises(ValueError, match="already declared"):
        pubs.parse(edited)


def test_an_uncounted_sender_needs_owed_and_is_listed_with_it():
    # No sender is uncounted in the fixture, so build one: a known hole must say what closes it.
    edited = copy.deepcopy(RAW)
    entry = _sender(edited, "grafana-contact-points")
    entry["mode"] = "uncounted"
    del entry["counted_by"]
    with pytest.raises(ValueError, match="owed"):
        pubs.parse(edited)
    entry["owed"] = "route it through Alertmanager"
    open_ = pubs.uncounted(pubs.parse(edited))
    assert [(s.name, s.owed, s.counted_by) for s in open_] == [
        ("grafana-contact-points", "route it through Alertmanager", "")
    ]


def test_load_reads_the_path_else_the_env_var(monkeypatch):
    monkeypatch.delenv(pubs.REGISTRY_ENV, raising=False)
    assert pubs.load(str(PUBLISHERS)) == pubs.load(PUBLISHERS)
    monkeypatch.setenv(pubs.REGISTRY_ENV, str(PUBLISHERS))
    assert pubs.registry_path() == PUBLISHERS
    assert pubs.load() == pubs.load(PUBLISHERS)


def test_no_path_and_no_env_var_is_a_value_error(monkeypatch):
    monkeypatch.delenv(pubs.REGISTRY_ENV, raising=False)
    with pytest.raises(ValueError, match=pubs.REGISTRY_ENV):
        pubs.load()
