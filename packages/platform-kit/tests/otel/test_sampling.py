from __future__ import annotations

import logging

import pytest
from opentelemetry import trace as otel_trace
from opentelemetry.sdk.trace import sampling
from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceFlags

from platform_kit.otel import sampling as s


def _child_ctx(trace_id: int) -> object:
    parent = SpanContext(trace_id=trace_id, span_id=1, is_remote=False, trace_flags=TraceFlags(TraceFlags.SAMPLED))
    return otel_trace.set_span_in_context(NonRecordingSpan(parent))


def test_children_past_the_cap_are_dropped_and_warned_once(caplog: pytest.LogCaptureFixture) -> None:
    b = s.BoundedTraceSampler(sampling.ALWAYS_ON, cap=2)
    assert b.cap == 2
    assert b.should_sample(None, 7, "root").decision == sampling.Decision.RECORD_AND_SAMPLE
    ctx = _child_ctx(7)
    got = [b.should_sample(ctx, 7, f"c{i}").decision for i in range(4)]
    assert got == [sampling.Decision.RECORD_AND_SAMPLE] * 2 + [sampling.Decision.DROP] * 2
    assert sum("trace_capped" in r.message for r in caplog.records) == 1
    # a new root for the same id restarts the budget
    b.should_sample(None, 7, "root")
    assert b.should_sample(ctx, 7, "again").decision == sampling.Decision.RECORD_AND_SAMPLE


def test_a_non_record_inner_decision_passes_through_untouched() -> None:
    b = s.BoundedTraceSampler(sampling.ALWAYS_OFF, cap=1)
    assert b.should_sample(_child_ctx(9), 9, "c").decision == sampling.Decision.DROP


def test_tracking_state_is_pruned_wholesale_past_max_tracked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(s, "MAX_TRACKED", 2)
    b = s.BoundedTraceSampler(sampling.ALWAYS_ON, cap=1)
    for tid in (1, 2):
        b.should_sample(None, tid, "root")
    b.should_sample(_child_ctx(1), 1, "c")
    b.should_sample(_child_ctx(1), 1, "c")  # capped
    b.should_sample(None, 3, "root")  # prunes
    assert b._counts == {3: 0}
    assert b._capped == set()


def test_cap_below_one_is_one_and_description_names_both() -> None:
    b = s.BoundedTraceSampler(sampling.ALWAYS_ON, cap=0)
    assert b.cap == 1
    assert b.get_description() == "BoundedTrace{cap=1,inner=AlwaysOnSampler}"


@pytest.mark.parametrize(("raw", "want"), [(None, 2000), ("", 2000), ("  ", 2000), ("5", 5), ("0", 1), ("-3", 1)])
def test_span_cap_parses(raw: str | None, want: int) -> None:
    assert s.span_cap(raw) == want


def test_span_cap_not_an_integer_is_the_default_and_logged(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        assert s.span_cap("lots", default=9) == 9
    assert "not an integer" in caplog.text


def test_env_sampler_reads_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OTEL_TRACES_SAMPLER", "always_off")
    assert s.env_sampler().get_description() == "AlwaysOffSampler"


def test_env_sampler_falls_back_when_the_reader_raises(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def boom() -> object:
        raise ValueError("bad arg")

    monkeypatch.setattr(sampling, "_get_from_env_or_default", boom)
    assert s.env_sampler().get_description().startswith("ParentBased{root:AlwaysOnSampler")
    assert "unreadable" in caplog.text


def test_env_sampler_falls_back_when_the_reader_is_gone_or_odd(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sampling, "_get_from_env_or_default", lambda: "not a sampler")
    assert s.env_sampler().get_description().startswith("ParentBased{root:AlwaysOnSampler")
    monkeypatch.delattr(sampling, "_get_from_env_or_default")
    assert s.env_sampler().get_description().startswith("ParentBased{root:AlwaysOnSampler")
