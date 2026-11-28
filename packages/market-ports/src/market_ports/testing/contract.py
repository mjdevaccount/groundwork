"""Recorded payload in, expected rows out: the adapter contract, as data.

A case file is JSON, read with exact decimals (`market_ports.http.decode_json`):

    {"cases": [
      {"name": "two quotes",
       "params": {"symbols": ["AAA", "BBB"]},
       "received_at": "<ISO-8601 instant, UTC>",
       "payload": {...the vendor body, verbatim...},
       "expect": [{...row fields...}, ...]},
      {"name": "renamed field", "params": {...}, "received_at": "...", "payload": {...},
       "expect_violation": "bid"}
    ]}

`expect` lists rows by field; each is validated into the row type the fetcher produced and
compared by value, so `"755"` and `"755.0"` are the same strike. Fields left out of an expected
row take the model's default. `source` defaults to the case's `source` (default: `"recorded"`).
`expect_violation` is a substring the `ContractViolation` detail must contain (`""` = any).
`expect_dropped` is what `transform` must report leaving out (`Receipt.drop`), by reason; a case
without it expects nothing dropped.

`write_cases` is the only writer: it refuses to write a case file that contains any credential
value it is given, so a recorder cannot leak a key into a fixture.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, ClassVar

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from market_ports.errors import ContractViolation
from market_ports.fetcher import Fetcher, Receipt
from market_ports.http import decode_json
from market_ports.models import Row

__all__ = ["ContractCase", "check_case", "check_cases", "load_cases", "write_cases"]


class ContractCase(BaseModel):
    """One recorded payload and what the adapter must make of it.

    Attributes:
        name: what the case pins, in a few words.
        params: the caller's query parameters (`Fetcher.transform_query` input).
        received_at: the `ts_recv` every row must carry.
        source: the provider name stamped as `source`.
        payload: the vendor's body, verbatim.
        expect: the rows, by field. Exactly one of `expect` / `expect_violation` is set.
        expect_violation: a substring of the expected `ContractViolation` detail.
        expect_dropped: what `transform` must report leaving out, count per reason.
        why: optional note on where the payload shape came from.
    """

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1)
    params: dict[str, Any] = Field(default_factory=dict)
    received_at: AwareDatetime
    source: str = "recorded"
    payload: Any
    expect: list[dict[str, Any]] | None = None
    expect_violation: str | None = None
    expect_dropped: dict[str, int] = Field(default_factory=dict)
    why: str | None = None

    def model_post_init(self, context: Any, /) -> None:
        """Refuse a case that expects both rows and a violation, or neither."""
        if (self.expect is None) == (self.expect_violation is None):
            raise ValueError(f"case {self.name!r}: set exactly one of `expect` and `expect_violation`")


def load_cases(path: str | Path) -> list[ContractCase]:
    """Read a case file: `{"cases": [...]}` or a single case object.

    Raises:
        ValueError: the file is not JSON or a case is malformed.
    """
    raw = decode_json(Path(path).read_bytes())
    items = raw["cases"] if isinstance(raw, Mapping) and "cases" in raw else [raw]
    return [ContractCase.model_validate(item) for item in items]


def write_cases(path: str | Path, cases: Sequence[ContractCase], *, secrets: Iterable[str]) -> None:
    """Write a case file, refusing one that contains any of `secrets` anywhere in its text.

    Args:
        path: the file to write.
        cases: the cases.
        secrets: every credential value bound while recording (blank values are ignored).

    Raises:
        ValueError: a secret appears in the serialized cases (the file is not written).
    """
    text = json.dumps({"cases": [c.model_dump(mode="json", exclude_none=True) for c in cases]}, indent=2)
    leaked = [i for i, v in enumerate(v for v in secrets if v and v.strip()) if v in text]
    if leaked:
        raise ValueError(f"refusing to write {Path(path).name}: it contains bound credential value(s) #{leaked}")
    Path(path).write_text(text + "\n", encoding="utf-8")


def _expected(case: ContractCase, actual: list[Row]) -> list[Row]:
    assert case.expect is not None
    if len(case.expect) != len(actual):
        raise AssertionError(f"case {case.name!r}: expected {len(case.expect)} rows, got {len(actual)}")
    out: list[Row] = []
    for want, got in zip(case.expect, actual, strict=True):
        fields = {"source": case.source, "ts_recv": case.received_at, **want}
        out.append(type(got).model_validate(fields))
    return out


def check_case(fetcher: Fetcher[Any, Any], case: ContractCase) -> list[Row]:
    """Run `fetcher.transform` over `case` and compare. Returns the rows produced.

    Raises:
        AssertionError: the rows differ (the message names the first differing field), or the
            expected violation did not happen, or an unexpected one did.
    """
    query = fetcher.transform_query(case.params)
    receipt = Receipt(case.source, case.received_at.astimezone(dt.UTC))
    try:
        rows: list[Row] = fetcher.transform_checked(query, case.payload, receipt, capability="contract")
    except ContractViolation as exc:
        if case.expect_violation is None:
            raise AssertionError(f"case {case.name!r}: unexpected contract violation: {exc.detail}") from exc
        if case.expect_violation not in exc.detail:
            raise AssertionError(
                f"case {case.name!r}: violation {exc.detail!r} does not mention {case.expect_violation!r}"
            ) from exc
        return []
    if receipt.dropped != case.expect_dropped:
        raise AssertionError(f"case {case.name!r}: dropped {receipt.dropped}, expected {case.expect_dropped}")
    if case.expect_violation is not None:
        raise AssertionError(f"case {case.name!r}: expected a contract violation, got {len(rows)} rows")
    for i, (got, want) in enumerate(zip(rows, _expected(case, rows), strict=True)):
        if got != want:
            diffs = [k for k in type(got).model_fields if getattr(got, k) != getattr(want, k)]
            first = diffs[0] if diffs else "?"
            raise AssertionError(
                f"case {case.name!r} row {i}: {first}: got {getattr(got, first, None)!r}, "
                f"expected {getattr(want, first, None)!r} (differing: {diffs})"
            )
    return rows


def check_cases(fetcher: Fetcher[Any, Any], cases: Iterable[ContractCase]) -> int:
    """`check_case` over every case; returns how many ran.

    Raises:
        AssertionError: as `check_case`, or `cases` is empty (an empty corpus proves nothing).
    """
    n = 0
    for case in cases:
        check_case(fetcher, case)
        n += 1
    if n == 0:
        raise AssertionError("no contract cases ran")
    return n
