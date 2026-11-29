"""The OSI codec: exact round trips, the OCC padded form, and refusals instead of rounding."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest

from market_ports.models import OptionRight
from market_ports.options import OsiSymbol, decode, encode, parse

EXP = dt.date(2026, 7, 17)


@pytest.mark.parametrize(
    ("root", "right", "strike", "symbol"),
    [
        ("ABC", OptionRight.CALL, Decimal(150), "ABC260717C00150000"),
        ("abc", "p", 150.5, "ABC260717P00150500"),
        ("XYZW", "C", "0.5", "XYZW260717C00000500"),
        ("Q1", OptionRight.PUT, 7, "Q1260717P00007000"),
        ("ABCDEF", "C", Decimal("99999.999"), "ABCDEF260717C99999999"),
    ],
)
def test_encode_and_decode_round_trip_exactly(
    root: str, right: OptionRight | str, strike: Decimal | int | float | str, symbol: str
) -> None:
    assert encode(root, EXP, right, strike) == symbol
    got = decode(symbol)
    assert got == OsiSymbol(root.upper(), EXP, OptionRight(str(right).upper()), Decimal(str(strike)))
    assert str(got) == symbol


def test_a_float_strike_is_read_through_its_repr_not_its_binary_value() -> None:
    assert Decimal(150.1) != Decimal("150.1")  # noqa: RUF032 - the binary value, on purpose
    assert encode("ABC", EXP, "C", 150.1) == "ABC260717C00150100"


def test_the_occ_padded_form_reads_and_writes() -> None:
    sym = decode("ABC   260717C00150000")
    assert sym == decode("ABC260717C00150000")
    assert sym.padded() == "ABC   260717C00150000"
    assert len(decode("ABCDEF260717P00001000").padded()) == 21


@pytest.mark.parametrize(
    "strike", [Decimal("150.0005"), Decimal(0), -1, Decimal("100000"), "abc", float("nan"), Decimal("Infinity")]
)
def test_a_strike_that_names_no_contract_is_refused_not_rounded(strike: Decimal | int | float | str) -> None:
    with pytest.raises(ValueError, match="strike"):
        encode("ABC", EXP, "C", strike)


@pytest.mark.parametrize("root", ["", "1ABC", "ABCDEFG", "AB-C"])
def test_a_root_that_is_not_one_is_refused(root: str) -> None:
    with pytest.raises(ValueError, match="root"):
        encode(root, EXP, "C", 1)


def test_a_right_that_is_not_c_or_p_is_refused() -> None:
    with pytest.raises(ValueError, match="OptionRight"):
        encode("ABC", EXP, "X", 1)


@pytest.mark.parametrize(
    "symbol",
    [
        "garbage",
        "ABC260717X00150000",
        "ABC26071C00150000",
        "abc260717C00150000",
        "ABC260717C00000000",
        "ABC261317C00150000",  # month 13
        "ABCDEFG260717C00150000",
    ],
)
def test_decode_refuses_and_parse_says_none(symbol: str) -> None:
    with pytest.raises(ValueError, match="OSI"):
        decode(symbol)
    assert parse(symbol) is None


def test_parse_reads_a_tape_value() -> None:
    assert parse(None) is None
    assert parse("") is None
    assert parse("ABC260717C00150000") == OsiSymbol("ABC", EXP, OptionRight.CALL, Decimal(150))
