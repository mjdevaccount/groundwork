"""The adapter's option rows equal an independent reference mapping's rows for the same JSON.

`cases/characterization.json` holds payloads and what an independent reference mapping produced
for each (`reference_rows`). Every field the two share is compared; the documented divergences
(market_ports.adapters.tradier._rows) are asserted as divergences, so neither side can drift
silently.
"""

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from market_ports import OptionQuote, OptionRight, Receipt
from market_ports.adapters.tradier import TradierChain
from market_ports.adapters.tradier._rows import greeks_ts
from market_ports.http import decode_json
from market_ports.queries import ChainQuery

CASES = json.loads((Path(__file__).parent / "cases" / "characterization.json").read_text())["cases"]
RAW = decode_json((Path(__file__).parent / "cases" / "characterization.json").read_text())["cases"]

#: Fields both produce from the vendor payload; the reference rows use the adapter's field names.
SHARED = (
    "underlying",
    "expiry",
    "strike",
    "bid",
    "ask",
    "last",
    "mid",
    "iv",
    "delta",
    "gamma",
    "theta",
    "vega",
    "rho",
    "bid_iv",
    "ask_iv",
    "smoothed_iv",
    "phi",
    "open",
    "high",
    "low",
    "close",
    "prev_close",
    "change",
    "change_pct",
    "expiration_type",
    "ts_event",
    "greeks_ts",
)
#: Counts the reference coerces absent -> 0; the adapter keeps absent as None (divergence 1).
#: adapter field -> vendor key.
COUNTS = {
    "volume": "volume",
    "open_interest": "open_interest",
    "bid_size": "bidsize",
    "ask_size": "asksize",
    "average_volume": "average_volume",
    "last_size": "last_volume",
}
#: Reference outputs computed from an application's own inputs; not the adapter's job (divergence 4).
#: `right` is the reference's C/P letter, compared to the adapter's enum on its own.
APPLICATION_SIDE = {"ts", "dte", "spot", "spread", "vanna", "charm", "iv_basis", "right"}
NOW = dt.datetime(2030, 1, 2, 15, 0, tzinfo=dt.UTC)


def _rows(case: dict[str, Any], raw: dict[str, Any]) -> list[OptionQuote]:
    query = ChainQuery(symbol=case["underlying"], expiration=case["expiry"])
    payload = {
        "quote": None,
        "chains": [{"expiration": case["expiry"], "body": {"options": {"option": raw["options"]}}}],
    }
    snaps = TradierChain().transform_checked(query, payload, Receipt("tradier", NOW))
    return list(snaps[0].quotes)


def _same(ref: Any, got: Any) -> bool:
    if ref is None or got is None:
        return ref is None and got is None
    if isinstance(got, Decimal):
        return float(got) == pytest.approx(ref, rel=1e-12, abs=1e-12)
    if isinstance(got, float):
        return got == pytest.approx(ref, rel=1e-12, abs=1e-12)
    if isinstance(got, dt.datetime):
        return got == dt.datetime.fromisoformat(ref)
    if isinstance(got, dt.date):
        return got.isoformat() == ref
    return bool(got == ref)


@pytest.mark.parametrize(("case", "raw"), list(zip(CASES, RAW, strict=True)), ids=[c["name"] for c in CASES])
def test_adapter_rows_equal_the_reference_rows(case: dict[str, Any], raw: dict[str, Any]) -> None:
    options = raw["options"] if isinstance(raw["options"], list) else [raw["options"]]
    rows = _rows(case, raw)
    assert len(rows) == len(case["reference_rows"]) == len(options)
    for opt, ref, row in zip(options, case["reference_rows"], rows, strict=True):
        assert set(ref) == set(SHARED) | set(COUNTS) | APPLICATION_SIDE, "the reference row changed shape"
        assert row.right is (OptionRight.CALL if ref["right"] == "C" else OptionRight.PUT)
        for field in SHARED:
            assert _same(ref[field], getattr(row, field)), (
                f"{case['name']}: reference {field}={ref[field]!r} vs adapter {getattr(row, field)!r}"
            )
        for field, vendor_key in COUNTS.items():
            got = getattr(row, field)
            if vendor_key in opt:
                assert got == ref[field], f"{case['name']}: {field}"
            else:
                assert (got, ref[field]) == (None, 0), f"{case['name']}: absent {vendor_key} must be None here, 0 there"


def test_the_corpus_covers_every_mapping_branch() -> None:
    refs = [r for c in CASES for r in c["reference_rows"]]
    assert any(r["iv"] is None and r["smoothed_iv"] is not None for r in refs), "smoothed iv never substitutes for iv"
    assert any(r["bid"] == 0 for r in refs), "a real zero bid"
    assert any(r["delta"] is None for r in refs) and any(r["gamma"] is None for r in refs), "garbage greeks nulled"
    assert any(r["ts_event"] for r in refs) and any(r["greeks_ts"] for r in refs), "both clocks"
    assert any(r["right"] == "P" for r in refs) and any(r["mid"] is None for r in refs), "puts, and no quote at all"
    assert all(len(c["reference_rows"]) for c in CASES)


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        ("2030-01-02 15:00:00", dt.datetime(2030, 1, 2, 15, tzinfo=dt.UTC)),
        ("2030-01-02T10:00:00-05:00", dt.datetime(2030, 1, 2, 15, tzinfo=dt.UTC)),
        ("2030-01-02T15:00:00Z", dt.datetime(2030, 1, 2, 15, tzinfo=dt.UTC)),
        ("yesterday", None),
        ("", None),
        (None, None),
    ],
)
def test_greeks_timestamp_forms(raw: str | None, want: dt.datetime | None) -> None:
    """The reference parser's forms: naive is UTC, junk is None."""
    assert greeks_ts(raw) == want
