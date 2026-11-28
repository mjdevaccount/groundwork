"""The contract kit, run the way every adapter runs it: recorded payload in, expected rows out."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from market_ports.testing import ContractCase, check_case, check_cases, load_cases, write_cases
from market_ports_tests.toy.adapter import ToyBars, ToyQuotes

CASES = Path(__file__).parent / "toy" / "cases"
RECV = "2030-01-02T15:00:05Z"


def test_the_toy_adapter_honours_its_recorded_contract() -> None:
    assert check_cases(ToyQuotes(), load_cases(CASES / "quotes.json")) == 4


@pytest.mark.parametrize("case", load_cases(CASES / "quotes.json"), ids=lambda c: c.name)
def test_each_case_individually(case: ContractCase) -> None:
    check_case(ToyQuotes(), case)


def _case(**kw: object) -> ContractCase:
    return ContractCase.model_validate({"name": "c", "received_at": RECV, "source": "toy", **kw})


def test_a_row_mismatch_names_the_field() -> None:
    case = _case(
        params={"symbols": ["A"]},
        payload={"data": [{"sym": "A", "bid": 1.0}]},
        expect=[{"symbol": "A", "vendor_symbol": "A", "bid": "2"}],
    )
    with pytest.raises(AssertionError, match=r"row 0: bid: got Decimal\('1.0'\), expected Decimal\('2'\)"):
        check_case(ToyQuotes(), case)


def test_a_count_mismatch_fails() -> None:
    case = _case(params={"symbols": ["A"]}, payload={"data": []}, expect=[{"symbol": "A", "vendor_symbol": "A"}])
    with pytest.raises(AssertionError, match="expected 1 rows, got 0"):
        check_case(ToyQuotes(), case)


def test_violation_expectations_are_checked_both_ways() -> None:
    drift = {"data": [{"symbol": "A"}]}
    with pytest.raises(AssertionError, match="unexpected contract violation"):
        check_case(ToyQuotes(), _case(params={"symbols": ["A"]}, payload=drift, expect=[]))
    with pytest.raises(AssertionError, match="does not mention 'zzz'"):
        check_case(ToyQuotes(), _case(params={"symbols": ["A"]}, payload=drift, expect_violation="zzz"))
    with pytest.raises(AssertionError, match="expected a contract violation"):
        check_case(ToyQuotes(), _case(params={"symbols": ["A"]}, payload={"data": []}, expect_violation=""))


def test_a_case_sets_exactly_one_expectation() -> None:
    with pytest.raises(ValidationError, match="exactly one"):
        _case(payload={})
    with pytest.raises(ValidationError, match="exactly one"):
        _case(payload={}, expect=[], expect_violation="x")


def test_an_empty_corpus_proves_nothing() -> None:
    with pytest.raises(AssertionError, match="no contract cases"):
        check_cases(ToyQuotes(), [])


def test_a_single_case_file_pins_both_range_boundaries(tmp_path: Path) -> None:
    # The toy vendor's `to` is INCLUSIVE; the common query is half-open. A bar at `start` is in,
    # a bar at `end` is out, whatever the vendor sent.
    f = tmp_path / "bars.json"
    bar = {"d": "2030-01-02", "o": 1, "h": 2.5, "l": 0.5, "c": 1.5, "v": 100}
    case = {
        "name": "one bar",
        "params": {
            "symbols": ["A"],
            "start": "2030-01-02T00:00:00Z",
            "end": "2030-01-03T00:00:00Z",
            "interval_s": 86400,
        },
        "received_at": RECV,
        "source": "toy",
        "payload": {"A": {"bars": [bar, {**bar, "d": "2030-01-03"}]}},
        "expect": [
            {
                "symbol": "A",
                "vendor_symbol": "A",
                "interval_s": 86400,
                "ts_event": "2030-01-02T00:00:00Z",
                "trade_date": "2030-01-02",
                "adjustment": "raw",
                "open": 1,
                "high": "2.5",
                "low": "0.5",
                "close": "1.50",
                "volume": 100,
            }
        ],
    }
    f.write_text(json.dumps(case))
    [loaded] = load_cases(f)
    [got] = check_case(ToyBars(), loaded)
    assert got.ts_recv == dt.datetime(2030, 1, 2, 15, 0, 5, tzinfo=dt.UTC)


def test_dropped_rows_are_part_of_the_contract() -> None:
    class Dropping(ToyQuotes):
        def transform(self, query, data, receipt):  # type: ignore[no-untyped-def]
            receipt.drop("no_timestamp")
            receipt.drop("never", 0)
            return super().transform(query, data, receipt)

    payload = {"data": []}
    with pytest.raises(AssertionError, match=r"dropped {'no_timestamp': 1}, expected {}"):
        check_case(Dropping(), _case(params={"symbols": ["A"]}, payload=payload, expect=[]))
    check_case(
        Dropping(), _case(params={"symbols": ["A"]}, payload=payload, expect=[], expect_dropped={"no_timestamp": 1})
    )


def test_write_cases_refuses_a_bound_credential(tmp_path: Path) -> None:
    case = _case(params={"symbols": ["A"]}, payload={"url": "/q?api_key=sekrit123"}, expect=[])
    with pytest.raises(ValueError, match="contains bound credential"):
        write_cases(tmp_path / "c.json", [case], secrets=["", "sekrit123"])
    assert not (tmp_path / "c.json").exists()
    write_cases(tmp_path / "c.json", [case], secrets=["other"])
    [back] = load_cases(tmp_path / "c.json")
    assert back.payload == {"url": "/q?api_key=sekrit123"}
