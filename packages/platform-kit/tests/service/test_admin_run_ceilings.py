"""admin_run.ceilings: each declared kind beside its measured runs; a blind ledger is never "no runs"."""

from __future__ import annotations

from platform_kit.service.admin_run import AdminRuns, ceilings


def _runs() -> AdminRuns:
    r = AdminRuns()
    r.declare("slow", idempotent=True, expect_s=60, note="upsert", tags=("nightly",))
    r.declare("fast", idempotent=False, expect_s=30)
    r.declare("new", idempotent=False, expect_s=10)
    return r


def test_must_fire_seconds_against_milliseconds_is_converted() -> None:
    """p95 of 45,000 ms is 45 s: a 60 s ceiling is real, a 30 s one is not. Unconverted, both would be."""
    rows = ceilings(
        _runs(),
        {
            "slow": {"runs": 9, "measurable": True, "p50_ms": 20000, "p95_ms": 45000},
            "fast": {"runs": 9, "measurable": True, "p50_ms": 20000, "p95_ms": 45000},
        },
    )
    by = {r["kind"]: r for r in rows}
    assert [r["kind"] for r in rows] == ["fast", "new", "slow"]
    assert by["slow"]["ceiling_is_real"] is True
    assert by["fast"]["ceiling_is_real"] is False
    assert by["slow"]["tags"] == ["nightly"] and by["slow"]["note"] == "upsert"


def test_an_unmeasured_kind_reads_no_runs_and_is_not_real() -> None:
    by = {r["kind"]: r for r in ceilings(_runs(), {})}
    assert by["new"]["measured"] == {"runs": 0, "measurable": False, "p50_ms": None, "p95_ms": None}
    assert by["new"]["ceiling_is_real"] is False


def test_a_blind_ledger_is_none_per_row_never_no_runs() -> None:
    rows = ceilings(_runs(), None)
    assert all(r["measured"] is None and r["ceiling_is_real"] is False for r in rows)


def test_too_few_runs_or_no_p95_is_not_real() -> None:
    by = {
        r["kind"]: r
        for r in ceilings(
            _runs(),
            {
                "slow": {"runs": 2, "measurable": False, "p50_ms": 1, "p95_ms": 1},
                "fast": {"runs": 9, "measurable": True, "p50_ms": None, "p95_ms": None},
            },
        )
    }
    assert by["slow"]["ceiling_is_real"] is False
    assert by["fast"]["ceiling_is_real"] is False
