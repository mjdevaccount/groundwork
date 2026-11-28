"""Alertmanager's night mute vs policy.night -- both directions, minute-exact, routed like Alertmanager."""

from __future__ import annotations

import json

import pytest
import yaml

from platform_kit.notify import policy as pol
from platform_kit.notify.alertmanager import PROBES, am_night_findings, landing_routes

from .files import POLICY

PARSED = pol.load(POLICY)

# A p1 route that never mutes, a p2 route (everything not p1/p3) muted by exactly the night window.
GOOD = """
route:
  receiver: p2
  routes:
    - matchers: ['tier="p1"']
      receiver: p1
    - matchers: ['tier!~"p1|p3|none"']
      receiver: p2
      mute_time_intervals: [quiet-night]
time_intervals:
  - name: quiet-night
    time_intervals:
      - times:
          - start_time: "22:00"
            end_time: "24:00"
          - start_time: "00:00"
            end_time: "07:00"
        location: Europe/Berlin
  - name: digest-window
    time_intervals:
      - times:
          - start_time: "08:00"
            end_time: "08:10"
        location: Europe/Berlin
"""
#: where GOOD's top-level `time_intervals:` block starts (a route's `mute_time_intervals:` also contains it)
TOP_TI = "\ntime_intervals:"


def test_the_good_shape_agrees():
    assert am_night_findings(GOOD, PARSED) == []


@pytest.mark.parametrize(
    ("old", "new", "says"),
    [
        ('end_time: "07:00"', 'end_time: "08:00"', "mutes 07:00-08:00"),  # an hour too late
        ('start_time: "22:00"', 'start_time: "23:00"', "leaves 22:00-23:00 loud"),  # an hour too late to start
        ('end_time: "07:00"', 'end_time: "06:59"', "leaves 06:59-07:00 loud"),  # one minute
        ("location: Europe/Berlin\n  - name: digest", "location: UTC\n  - name: digest", "location 'UTC'"),
        ("mute_time_intervals: [quiet-night]", "mute_time_intervals: []", "want exactly ['quiet-night']"),
        (
            '      - times:\n          - start_time: "22:00"',
            "      - weekdays: ['monday:friday']\n        times:\n          - start_time: \"22:00\"",
            "weekdays",
        ),
    ],
)
def test_a_drifted_window_fires(old, new, says):
    assert old in GOOD, f"fixture edit {old!r} no longer applies"
    found = am_night_findings(GOOD.replace(old, new, 1), PARSED)
    assert any(says in f for f in found), found


def test_a_window_with_no_times_mutes_the_whole_day():
    whole_day = """
time_intervals:
  - name: quiet-night
    time_intervals:
      - location: Europe/Berlin
"""
    found = am_night_findings(GOOD[: GOOD.index(TOP_TI)] + whole_day, PARSED)
    assert found == ["quiet-night mutes 07:00-22:00 that the policy night does not"]


def test_a_moved_policy_hour_fires_against_the_unchanged_file():
    raw = json.loads(POLICY.read_text(encoding="utf-8"))
    raw["night"]["end_hour"] = 6
    assert any("mutes 06:00-07:00" in f for f in am_night_findings(GOOD, pol.parse(raw)))


def test_a_missing_or_doubled_interval_fires():
    assert am_night_findings(GOOD.replace("name: quiet-night", "name: other"), PARSED) == [
        "time interval 'quiet-night' is defined 0 times, want exactly 1"
    ]
    doubled = GOOD + "  - name: quiet-night\n    time_intervals: []\n"
    assert "defined 2 times" in am_night_findings(doubled, PARSED)[0]


def test_a_legacy_mute_time_intervals_block_is_read_and_another_name_is_judged():
    legacy = GOOD.replace("time_intervals:\n  - name: quiet-night", "mute_time_intervals:\n  - name: quiet-night", 1)
    assert legacy != GOOD
    assert am_night_findings(legacy, PARSED) == []
    renamed = GOOD.replace("quiet-night", "nights")
    assert am_night_findings(renamed, PARSED, interval="nights") == []


# Each of these shapes PASSED a check that only asked "does some route list the interval".
TI = GOOD[GOOD.index(TOP_TI) + 1 :]  # the top-level block, not a route's mute_time_intervals key
WEEKEND = """  - name: weekend
    time_intervals:
      - weekdays: ['saturday', 'sunday']
"""
P2_NEG = """['tier!~"p1|p3|none"']"""

MIS_MUTED = {
    "the muted route matches nothing, so p2 falls to the unmuted root": (
        """
  routes:
    - matchers: ['tier="never"']
      receiver: p2
      mute_time_intervals: [quiet-night]
""",
        "a p2 alert lands on receiver 'p2', which mutes with []",
    ),
    "the mute is on the p1 route only": (
        """
  routes:
    - matchers: ['tier="p1"']
      receiver: p1
      mute_time_intervals: [quiet-night]
""",
        "p1 must always wake",
    ),
    "an extra interval in the same list mutes p2 all weekend": (
        f"""
  routes:
    - matchers: {P2_NEG}
      receiver: p2
      mute_time_intervals: [quiet-night, weekend]
""",
        "want exactly ['quiet-night']",
    ),
    "an unmuted sibling catches p2 first": (
        f"""
  routes:
    - matchers: ['tier=~"p2|"']
      receiver: p2
    - matchers: {P2_NEG}
      receiver: p2
      mute_time_intervals: [quiet-night]
""",
        "which mutes with []",
    ),
    "an unmuted sibling keyed on ANOTHER label catches a p2 that carries it": (
        f"""
  routes:
    - matchers: ['severity="warning"']
      receiver: p2
    - matchers: {P2_NEG}
      receiver: p2
      mute_time_intervals: [quiet-night]
""",
        "with severity='warning' lands on receiver 'p2', which mutes with []",
    ),
    "an unmuted sibling keyed on a regex of literals catches each one": (
        f"""
  routes:
    - matchers: ['team=~"db|web"']
      receiver: p2
    - matchers: {P2_NEG}
      receiver: p2
      mute_time_intervals: [quiet-night]
""",
        "with team='web' lands on receiver 'p2', which mutes with []",
    ),
    "a bare string, not a list": (
        f"""
  routes:
    - matchers: {P2_NEG}
      receiver: p2
      mute_time_intervals: quiet-night-and-more
""",
        "not a list",
    ),
    "the p2 route is only active inside another window": (
        f"""
  routes:
    - matchers: {P2_NEG}
      receiver: p2
      mute_time_intervals: [quiet-night]
      active_time_intervals: [weekend]
""",
        "only active in",
    ),
    "the mute is on the root": (
        """
  mute_time_intervals: [quiet-night]
""",
        "root route",
    ),
}


@pytest.mark.parametrize("why", list(MIS_MUTED))
def test_a_mis_muted_route_tree_fires(why):
    routes, says = MIS_MUTED[why]
    found = am_night_findings("route:\n  receiver: p2" + routes + TI + WEEKEND, PARSED)
    assert any(says in f for f in found), found


def test_a_non_literal_regex_and_a_negative_matcher_add_no_probe_variant():
    # `.+` cannot be enumerated and `!=` routes AWAY from a value: neither yields a probe label.
    routes = f"""
  routes:
    - matchers: ['team=~".+"', 'env!="dev"']
      receiver: p2
      mute_time_intervals: [quiet-night]
    - matchers: {P2_NEG}
      receiver: p2
      mute_time_intervals: [quiet-night]
"""
    found = am_night_findings("route:\n  receiver: p2" + routes + TI, PARSED)
    assert not any(" with " in f for f in found), found


def test_an_unlabelled_alert_is_judged_as_p2():
    # tier="p2" (not the negation) leaves an UNLABELLED alert on the unmuted root: a 03:00 page.
    found = am_night_findings(GOOD.replace(P2_NEG, """['tier="p2"']"""), PARSED)
    assert found == ["a unlabelled alert lands on receiver 'p2', which mutes with [], want exactly ['quiet-night']"]


def test_continue_routes_are_all_judged_and_legacy_match_is_read():
    audit = """    - match_re: {tier: '.*'}
      receiver: audit
      continue: true
"""
    yml = GOOD.replace("  routes:\n", "  routes:\n" + audit, 1)
    found = am_night_findings(yml, PARSED)
    assert any("receiver 'audit', which mutes with []" in f for f in found), found
    root = yaml.safe_load(yml)["route"]
    assert [r["receiver"] for r in landing_routes(root, PROBES["p1"])] == ["audit", "p1"]
    assert [r["receiver"] for r in landing_routes(root, PROBES["unlabelled"])] == ["audit", "p2"]


def test_legacy_match_and_a_quoted_matcher_value_route():
    root = yaml.safe_load("""
receiver: root
routes:
  - match: {tier: p1}
    receiver: p1
  - matchers: ['msg="say \\"hi\\""']
    receiver: quoted
""")
    assert [r["receiver"] for r in landing_routes(root, PROBES["p1"])] == ["p1"]
    assert [r["receiver"] for r in landing_routes(root, {"msg": 'say "hi"'})] == ["quoted"]
    assert [r["receiver"] for r in landing_routes(root, {})] == ["root"]


def test_an_unparseable_matcher_or_bad_time_is_blind():
    with pytest.raises(ValueError, match="matcher"):
        am_night_findings(GOOD.replace("""['tier="p1"']""", "['tier ~ p1']"), PARSED)
    with pytest.raises(ValueError, match="quote it"):
        am_night_findings(GOOD.replace('"22:00"', "22:00"), PARSED)
    with pytest.raises(ValueError, match=r"outside 00:00\.\.24:00"):
        am_night_findings(GOOD.replace('"07:00"', '"25:00"', 1), PARSED)


def test_not_an_alertmanager_file_is_blind_not_clean():
    with pytest.raises(ValueError, match="top-level `route`"):
        am_night_findings("just: a map\n", PARSED)
    with pytest.raises(ValueError, match="top-level `route`"):
        am_night_findings("- a list\n", PARSED)
    with pytest.raises(ValueError, match="is not HH:MM"):
        am_night_findings(GOOD.replace('"07:00"', '"7 am"', 1), PARSED)
