"""`http.image.refused_lines`: the guarded fetch's refusals as exposition lines a scraper reads,
absent until the first refusal, one series per reason, the metric name the caller's."""

from __future__ import annotations

from collections import Counter

import pytest

from platform_kit.http import image as f


def test_absent_until_a_refusal_then_one_series_per_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(f, "REFUSED", Counter())
    assert f.refused_lines("svc_image_refused_total") == []
    f.REFUSED["scheme"] += 2
    f.REFUSED["non_public_address"] += 1
    assert f.refused_lines("svc_image_refused_total", "help") == [
        "# HELP svc_image_refused_total help",
        "# TYPE svc_image_refused_total counter",
        'svc_image_refused_total{reason="non_public_address"} 1',
        'svc_image_refused_total{reason="scheme"} 2',
    ]


def test_a_reason_is_escaped(monkeypatch: pytest.MonkeyPatch) -> None:
    quote = chr(34)
    monkeypatch.setattr(f, "REFUSED", Counter({f"a{quote}b": 1}))
    assert (
        f.refused_lines("svc_image_refused_total")[-1]
        == "svc_image_refused_total{reason=" + quote + "a" + chr(92) + quote + "b" + quote + "} 1"
    )


@pytest.mark.asyncio
async def test_must_fire_a_real_refusal_is_rendered(monkeypatch: pytest.MonkeyPatch) -> None:
    """The counter `check_url` bumps is the one rendered: a refused scheme shows up as a series."""
    monkeypatch.setattr(f, "REFUSED", Counter())
    with pytest.raises(f.UnsafeUrlError):
        await f.check_url("ftp://example.com/x.png")
    lines = f.refused_lines("svc_image_refused_total")
    assert any(line.startswith("svc_image_refused_total{reason=") for line in lines)


def test_a_non_counter_name_is_refused() -> None:
    with pytest.raises(ValueError, match="_total"):
        f.refused_lines("svc_image_refused")
