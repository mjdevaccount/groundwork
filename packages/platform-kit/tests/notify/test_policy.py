"""The policy reader: shared cases, the pin, must-fire, the name guards, the path resolution."""

from __future__ import annotations

import copy
import datetime as dt
import json

import pytest

from platform_kit.notify import policy as pol

from .files import CASES, POLICY

RAW = json.loads(POLICY.read_text(encoding="utf-8"))
CASES_RAW = json.loads(CASES.read_text(encoding="utf-8"))
PARSED = pol.load(POLICY)
ALL = [(fn, c) for fn in pol.CASE_KEYS for c in CASES_RAW.get(fn, [])]


@pytest.mark.parametrize(("fn", "case"), ALL, ids=[f"{fn}-{n}" for n, (fn, _c) in enumerate(ALL)])
def test_the_shared_cases_hold(fn, case):
    assert pol.run_case(PARSED, fn, case) == case["out"], case["why"]


def test_every_required_section_has_cases():
    for fn in CASES_RAW["required"]:
        assert CASES_RAW.get(fn), f"cases file has no {fn} cases"


def test_an_unknown_case_section_is_refused():
    with pytest.raises(ValueError, match="unknown case section"):
        pol.run_case(PARSED, "nope", {"in": {}})


def test_the_fixture_policy_is_pinned_by_its_cases():
    assert pol.check_pin(POLICY, CASES) is None
    assert pol.check_pin(str(POLICY), str(CASES)) is None


def test_the_pin_fires_on_an_edit_and_ignores_crlf(tmp_path):
    p, c = tmp_path / "p.json", tmp_path / "c.json"
    c.write_bytes(CASES.read_bytes())
    p.write_bytes(POLICY.read_bytes().replace(b'"reserve": 75', b'"reserve": 80'))
    msg = pol.check_pin(p, c)
    assert msg is not None and "p.json sha256" in msg and "c.json pins" in msg
    p.write_bytes(POLICY.read_bytes().replace(b"\n", b"\r\n"))
    assert pol.check_pin(p, c) is None


@pytest.mark.parametrize(
    ("where", "key", "value"),
    [
        (("quota",), "reserve", 80),
        (("publisher_cap",), "per_utc_day", 41),
        (("layout",), "ledger_dir", "x"),
        (("night",), "start_hour", 23),
        (("night",), "end_hour", 6),
        (("quota", "reserve_exempt"), "pager-heartbeat", None),
        (("publisher_cap", "exempt"), "high-volume-feed", None),
    ],
)
def test_must_fire_one_moved_number_fails_the_shared_cases(where, key, value):
    edited = copy.deepcopy(RAW)
    node = edited
    for part in where:
        node = node[part]
    if value is None:
        del node[key]
    else:
        node[key] = value
    assert pol.case_failures(pol.parse(edited), CASES_RAW), f"moving {'.'.join(where)}.{key} broke no case"


def test_the_fixture_policy_breaks_no_case():
    assert pol.case_failures(PARSED, CASES_RAW) == []


@pytest.mark.parametrize(
    ("where", "key", "value"),
    [
        ("layout", "ledger_dir", "../../../home/someone"),
        ("layout", "ledger_dir", "a/b"),
        ("layout", "deferred_dir", ".."),
        ("layout", "undelivered_dir", "../x"),
        ("layout", "ledger_dir", ""),
        ("layout", "digest_file", "lines"),
        ("layout", "digest_file", "a/../b"),
        ("night", "tz", "../etc"),
        ("quota", "reserve", -1),
        ("quota", "daily_messages", "250"),
        ("quota", "daily_messages", True),
        ("night", "start_hour", 25),
        ("night", "start_hour", 5),  # 05..07 does not wrap midnight: every reader would misread it
    ],
)
def test_an_unsafe_name_or_bad_number_is_refused(where, key, value):
    edited = copy.deepcopy(RAW)
    edited[where][key] = value
    with pytest.raises(ValueError, match=rf"{where}\.{key}|night window"):
        pol.parse(edited)


def test_an_unknown_schema_or_a_non_bool_flag_is_refused():
    with pytest.raises(ValueError, match="schema 2"):
        pol.parse({**RAW, "schema": 2})
    edited = copy.deepcopy(RAW)
    edited["tiers"]["p2"]["capped"] = 1
    with pytest.raises(ValueError, match=r"tiers\.p2: a flag is not a bool"):
        pol.parse(edited)


def test_an_unsafe_exempt_publisher_is_refused():
    edited = copy.deepcopy(RAW)
    edited["quota"]["reserve_exempt"]["../x"] = "r"
    with pytest.raises(ValueError, match="unsafe"):
        pol.parse(edited)


def test_night_hours_are_the_policy_window():
    assert PARSED.night_hours() == frozenset([22, 23, 0, 1, 2, 3, 4, 5, 6])


def test_an_unknown_tier_is_judged_as_p2():
    args = ("x", 40, 200, 12, True, True)
    assert PARSED.decide("p9", *args) == PARSED.decide("p2", *args) == pol.HOLD_CAP


def test_wants_probe_only_where_the_reserve_could_hold():
    assert PARSED.wants_probe("p2", "x", has_sink=True)
    assert not PARSED.wants_probe("p2", "x", has_sink=False)  # a hold with nowhere to land pushes anyway
    assert not PARSED.wants_probe("p2", "pager-heartbeat", has_sink=True)  # reserve-exempt
    assert not PARSED.wants_probe("p1", "x", has_sink=True)
    assert PARSED.wants_probe("p9", "x", has_sink=True)  # unknown = p2


def test_shell_lines_are_quoted_and_carry_every_tier_flag():
    lines = pol.shell_lines(PARSED)
    assert "_ENP_RESERVE='75'" in lines and "_ENP_CAP='40'" in lines
    assert "_ENP_UNDELIVERED_DIR='undelivered'" in lines
    assert "_ENP_RESERVE_EXEMPT=' delivery-canary pager-heartbeat '" in lines
    assert "_ENP_P1_PUSHES='1'" in lines and "_ENP_P3_PUSHES='0'" in lines
    assert sum(ln.startswith("_ENP_P") for ln in lines) == 3 * 5
    assert all(ln.count("'") == 2 for ln in lines)


def test_case_rows_flatten_null_and_bools():
    rows = pol.case_rows(CASES_RAW)
    assert len(rows) == len(ALL)
    blind = next(r for r in rows if "BLIND" in r)
    assert "\t\t" in blind  # remaining=null -> empty field
    assert rows[0] == "decide\tan ordinary p2 by day with plenty left pushes\tp2\tx\t0\t200\t12\t1\t1\tpush"


# --- the strictest reader's refusals, folded into parse() ---


@pytest.mark.parametrize(
    "value",
    ["v1/account", "/v1/../account", "//evil.example/v1", "/v1/account?x=1", "", 7, None],
)
def test_a_bad_account_path_is_refused(value):
    edited = copy.deepcopy(RAW)
    edited["quota"]["account_path"] = value
    with pytest.raises(ValueError, match="account_path"):
        pol.parse(edited)


def test_a_missing_account_path_is_refused():
    edited = copy.deepcopy(RAW)
    del edited["quota"]["account_path"]
    with pytest.raises(KeyError):
        pol.parse(edited)


def test_the_account_path_is_read():
    assert PARSED.account_path == "/v1/account"


@pytest.mark.parametrize(
    ("where", "key", "value"),
    [
        ("quota", "reserve", 251),
        ("publisher_cap", "per_utc_day", 251),
        ("publisher_cap", "per_utc_day", 0),
        ("layout", "publisher_max_len", 256),
    ],
)
def test_a_count_past_one_days_quota_is_refused(where, key, value):
    edited = copy.deepcopy(RAW)
    edited[where][key] = value
    with pytest.raises(ValueError, match=rf"{where}\.{key}"):
        pol.parse(edited)


def test_an_exempt_publisher_with_dotdot_is_refused():
    edited = copy.deepcopy(RAW)
    edited["publisher_cap"]["exempt"]["a..b"] = "r"
    with pytest.raises(ValueError, match="unsafe"):
        pol.parse(edited)


def test_strict_night_refuses_24_and_the_default_keeps_it():
    edited = copy.deepcopy(RAW)
    edited["night"]["start_hour"], edited["night"]["end_hour"] = 24, 0
    assert pol.parse(edited).night_hours() == frozenset()
    with pytest.raises(ValueError, match="start_hour"):
        pol.parse(edited, strict_night=True)
    assert pol.parse(RAW, strict_night=True) == PARSED


# --- which file: a path, else the env var, never a packaged default ---


def test_load_reads_the_path_else_the_env_var(monkeypatch):
    monkeypatch.delenv(pol.POLICY_ENV, raising=False)
    assert pol.load(str(POLICY)) == PARSED
    monkeypatch.setenv(pol.POLICY_ENV, str(POLICY))
    assert pol.policy_path() == POLICY
    assert pol.load() == PARSED


def test_no_path_and_no_env_var_is_a_value_error(monkeypatch):
    monkeypatch.delenv(pol.POLICY_ENV, raising=False)
    with pytest.raises(ValueError, match=pol.POLICY_ENV):
        pol.load()
    monkeypatch.setenv(pol.POLICY_ENV, "")
    with pytest.raises(ValueError, match="no notify policy configured"):
        pol.policy_path()


# --- sent_today: blind is not zero ---

UTC_NOON = dt.datetime(2026, 11, 26, 12, 0, tzinfo=dt.UTC)


def test_sent_today_counts_non_blank_lines_per_publisher(tmp_path):
    day = tmp_path / "sent" / "20261126"
    day.mkdir(parents=True)
    (day / "health-probe").write_text("12:00:00 4\n12:05:00 3\n\n", encoding="ascii")
    (day / "crashloop-watch").write_text("01:00:00 5\n", encoding="ascii")
    (tmp_path / "sent" / "20261125").mkdir()
    (tmp_path / "sent" / "20261125" / "health-probe").write_text("x\n", encoding="ascii")
    assert PARSED.sent_today(tmp_path, UTC_NOON) == {"health-probe": 2, "crashloop-watch": 1}


def test_sent_today_reads_the_utc_day_of_a_local_time(tmp_path):
    (tmp_path / "sent" / "20261126").mkdir(parents=True)
    (tmp_path / "sent" / "20261126" / "p").write_text("a\n", encoding="ascii")
    local_evening = dt.datetime(2026, 11, 25, 20, 0, tzinfo=dt.timezone(dt.timedelta(hours=-5)))
    assert PARSED.sent_today(str(tmp_path), local_evening) == {"p": 1}


def test_sent_today_missing_day_is_empty_not_none(tmp_path):
    assert PARSED.sent_today(tmp_path, UTC_NOON) == {}


def test_sent_today_unreadable_is_none_not_zero(tmp_path):
    # the day "dir" is a FILE: iterdir raises NotADirectoryError (an OSError) on every platform
    (tmp_path / "sent").mkdir()
    (tmp_path / "sent" / "20261126").write_text("not a dir", encoding="ascii")
    assert PARSED.sent_today(tmp_path, UTC_NOON) is None
