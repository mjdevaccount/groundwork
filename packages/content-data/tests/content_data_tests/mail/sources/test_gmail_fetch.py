"""One message Gmail refuses must not fail a whole ingest cycle; the network gets a bounded retry.

WHAT THIS PINS. When one `messages.get(format=full)` comes back HTTP 400 `failedPrecondition` and
the exception escapes the dlt generator, the whole extract step fails (`PipelineStepFailed`) and
every other message in the window is lost for that cycle; one TLS handshake timeout does the same.
The three verdicts
(SKIP / RETRY / FAIL) are pure logic over the exception, so these tests build REAL `HttpError`s
from fake responses -- no Gmail, no DB. Sleep is injected so retries cost nothing and can be
COUNTED.

The FAIL cases matter as much as the SKIP ones: a 401/403 skipped as "one bad message" would turn
a dead credential into a run that reports success while landing nothing.
"""

from __future__ import annotations

import json
from typing import Any

import httplib2
import pytest
from googleapiclient.errors import HttpError

from content_data.mail.sources import gmail
from content_data.mail.sources.gmail_fetch import (
    DEGRADED_MIN_SKIPS,
    DEGRADED_SKIP_FRACTION,
    FETCH_ATTEMPTS,
    SKIPPED_IDS_SHOWN,
    FetchStats,
    Verdict,
    classify,
    fetch_message,
)
from content_data_tests._fakes import sink


class _Resp(dict):
    """httplib2.Response stand-in: a dict carrying `.status` and `.reason`."""

    def __init__(self, status: int, reason: str = "") -> None:
        super().__init__(status=str(status))
        self.status = status
        self.reason = reason


def _http_error(status: int, reason: str = "", message: str = "boom") -> HttpError:
    body: dict[str, Any] = {"error": {"code": status, "message": message}}
    if reason:
        body["error"]["errors"] = [{"reason": reason, "message": message}]
    return HttpError(_Resp(status), json.dumps(body).encode(), uri="https://gmail/messages/x")


# ── classify ───────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("exc", "want"),
    [
        # the 11-11 04:25Z message, as Gmail sent it
        (_http_error(400, "failedPrecondition", "Precondition check failed."), Verdict.SKIP),
        (_http_error(400, "invalidArgument", "Invalid id value"), Verdict.SKIP),
        (_http_error(404, "notFound", "Requested entity was not found."), Verdict.SKIP),
        (_http_error(410), Verdict.SKIP),
        (_http_error(500, "backendError"), Verdict.RETRY),
        (_http_error(503), Verdict.RETRY),
        (_http_error(429, "rateLimitExceeded"), Verdict.RETRY),
        (_http_error(403, "userRateLimitExceeded"), Verdict.RETRY),
        (_http_error(403, "insufficientPermissions"), Verdict.FAIL),
        (_http_error(401, "authError", "Invalid Credentials"), Verdict.FAIL),
        (_http_error(409), Verdict.FAIL),
        # the 11-11 03:40Z failure: socket.timeout IS TimeoutError
        (TimeoutError("_ssl.c:1067: The handshake operation timed out"), Verdict.RETRY),
        (ConnectionResetError(104, "Connection reset by peer"), Verdict.RETRY),
        (httplib2.ServerNotFoundError("Unable to find the server at gmail.googleapis.com"), Verdict.RETRY),
        (ValueError("bad shape"), Verdict.FAIL),
        (KeyError("id"), Verdict.FAIL),
    ],
)
def test_classify(exc: BaseException, want: Verdict) -> None:
    assert classify(exc) is want


# ── fetch_message ──────────────────────────────────────────────────────────────────────────


class _FakeGmail:
    """`service.users().messages().get(...).execute()` scripted per message id: each id maps
    to a list of outcomes consumed in order (an exception is raised, anything else returned)."""

    def __init__(self, script: dict[str, list[Any]], ids: list[str] | None = None) -> None:
        self.script = script
        self.ids = ids or list(script)
        self.calls: dict[str, int] = {}

    def users(self) -> _FakeGmail:
        return self

    def messages(self) -> _FakeGmail:
        return self

    def get(self, *, userId: str, id: str, format: str) -> _Call:
        assert (userId, format) == ("me", "full")
        return _Call(self, id)

    def list(self, **_kw: Any) -> _ListCall:
        return _ListCall({"messages": [{"id": i} for i in self.ids]})

    def list_next(self, _req: Any, _resp: Any) -> None:
        return None


class _Call:
    def __init__(self, svc: _FakeGmail, mid: str) -> None:
        self.svc, self.mid = svc, mid

    def execute(self) -> Any:
        n = self.svc.calls.get(self.mid, 0)
        self.svc.calls[self.mid] = n + 1
        outcomes = self.svc.script[self.mid]
        out = outcomes[min(n, len(outcomes) - 1)]
        if isinstance(out, BaseException):
            raise out
        return out


class _ListCall:
    def __init__(self, resp: dict[str, Any]) -> None:
        self.resp = resp

    def execute(self) -> dict[str, Any]:
        return self.resp


def _msg(mid: str) -> dict[str, Any]:
    return {
        "id": mid,
        "threadId": "t",
        "labelIds": ["L"],
        "internalDate": "1762835100000",
        "snippet": "",
        "payload": {"headers": [], "mimeType": "text/plain", "body": {}},
    }


def test_refused_message_is_skipped_once_and_counted() -> None:
    svc = _FakeGmail({"msg-refused-0001": [_http_error(400, "failedPrecondition", "Precondition check failed.")]})
    stats, sleeps = FetchStats(), []
    assert fetch_message(svc, "msg-refused-0001", stats, sleep=sleeps.append) is None
    assert svc.calls == {"msg-refused-0001": 1}, "a per-message refusal must not be retried"
    assert sleeps == []
    assert (stats.attempted, stats.fetched) == (1, 0)
    assert stats.skipped == [{"msg_id": "msg-refused-0001", "status": 400, "reason": "failedPrecondition"}]


def test_tls_handshake_timeout_is_retried_then_lands() -> None:
    tls = TimeoutError("_ssl.c:1067: The handshake operation timed out")
    svc = _FakeGmail({"m1": [tls, tls, _msg("m1")]})
    stats, sleeps = FetchStats(), []
    assert fetch_message(svc, "m1", stats, sleep=sleeps.append) == _msg("m1")
    assert svc.calls == {"m1": 3}
    assert sleeps == [1.0, 2.0]
    assert (stats.fetched, stats.retries, stats.skipped) == (1, 2, [])


def test_persistent_5xx_is_bounded_then_fails_the_run() -> None:
    svc = _FakeGmail({"m1": [_http_error(503)]})
    stats = FetchStats()
    with pytest.raises(HttpError) as ei:
        fetch_message(svc, "m1", stats, sleep=lambda _s: None)
    assert ei.value.resp.status == 503, "the ORIGINAL error must surface, not a RetryError"
    assert svc.calls == {"m1": FETCH_ATTEMPTS}
    assert stats.skipped == [], "an exhausted retry is a failure, never a silent skip"


def test_auth_failure_fails_the_run_without_retry() -> None:
    svc = _FakeGmail({"m1": [_http_error(401, "authError", "Invalid Credentials")]})
    stats = FetchStats()
    with pytest.raises(HttpError):
        fetch_message(svc, "m1", stats, sleep=lambda _s: None)
    assert svc.calls == {"m1": 1}
    assert stats.skipped == []


# ── FetchStats verdict ─────────────────────────────────────────────────────────────────────


def _stats(attempted: int, skipped: int) -> FetchStats:
    s = FetchStats(attempted=attempted, fetched=attempted - skipped)
    s.skipped = [{"msg_id": f"m{i}", "status": 400, "reason": "x"} for i in range(skipped)]
    return s


def test_one_poisoned_message_in_a_normal_batch_is_not_degraded() -> None:
    s = _stats(50, 1)
    assert s.degraded_reason() is None
    assert s.summary()["skipped"] == 1 and s.summary()["degraded"] is False


def test_skips_past_the_fraction_are_degraded() -> None:
    n = int(50 * DEGRADED_SKIP_FRACTION) + 1
    s = _stats(50, n)
    assert s.degraded_reason() is not None and f"{n}/50" in s.degraded_reason()
    assert s.summary()["degraded"] is True
    assert _stats(10, DEGRADED_MIN_SKIPS).degraded_reason() is not None
    assert _stats(0, 0).degraded_reason() is None


@pytest.mark.parametrize(("attempted", "skipped"), [(4, 1), (1, 1), (3, 2)])
def test_a_stuck_message_in_a_quiet_window_is_counted_not_degraded(attempted, skipped) -> None:
    """Review-gate note on td#2970: the window is re-listed and a refused id re-tried every run,
    so ONE permanently refused message among 4 in `newer_than:7d` reads 25% on every 5-minute
    run for a week. Over the fraction, under the floor: counted, never degraded."""
    s = _stats(attempted, skipped)
    assert s.skip_fraction > DEGRADED_SKIP_FRACTION
    assert skipped < DEGRADED_MIN_SKIPS
    assert s.degraded_reason() is None
    assert s.summary()["skipped"] == skipped


def test_summary_keeps_the_exact_count_but_bounds_the_id_list() -> None:
    s = _stats(100, 60)
    assert s.summary()["skipped"] == 60
    assert len(s.summary()["skipped_ids"]) == SKIPPED_IDS_SHOWN


# ── through the dlt resource and onto the unit-of-work handle ───────────────────────────────────


def test_emails_resource_lands_the_rest_when_one_message_is_refused(monkeypatch) -> None:
    svc = _FakeGmail(
        {
            "a": [_msg("a")],
            "bad": [_http_error(400, "failedPrecondition", "Precondition check failed.")],
            "c": [_msg("c")],
        }
    )
    monkeypatch.setattr(gmail, "_gmail_service", lambda _p: svc)
    stats = FetchStats()
    rows = list(gmail.emails_resource(label_ids=["L"], token_path="unused", stats=stats))
    assert [r["msg_id"] for r in rows] == ["a", "c"]
    # dlt must hand the resource the SAME stats object, or the run's report would read zero
    assert stats.summary()["skipped_ids"] == ["bad"]
    assert (stats.attempted, stats.fetched) == (3, 2)


_POISONED = {
    "a": [_msg("a")],
    "msg-refused-0001": [_http_error(400, "failedPrecondition", "Precondition check failed.")],
    "c": [_msg("c")],
}


def test_real_dlt_extract_hands_the_source_the_same_stats(monkeypatch, tmp_path) -> None:
    """Review-gate finding on td#2970: the resource test above calls the generator function
    directly, so it never proves @dlt.source + pipeline extract pass `stats` BY REFERENCE. If dlt
    copied it, the generator would count skips on a copy and run() would report a clean fetch
    while messages were skipped -- a silent green. This drives dlt's real extract."""
    import dlt

    monkeypatch.setattr(gmail, "_gmail_service", lambda _p: _FakeGmail(_POISONED))
    stats = FetchStats()
    pipeline = dlt.pipeline(pipeline_name="gmail_extract_test", pipelines_dir=str(tmp_path))
    pipeline.extract(gmail.gmail_source(label_ids=["L"], token_path="unused", stats=stats))
    assert stats.attempted > 0
    assert len(stats.skipped) == 1 and stats.skipped[0]["msg_id"] == "msg-refused-0001"
    assert (stats.attempted, stats.fetched) == (3, 2)


def test_run_reports_the_skip_end_to_end(monkeypatch, tmp_path) -> None:
    """run() -> gmail_source -> pipeline.run (extract, normalize, load) -> report_fetch, with
    dlt's own `dummy` destination standing in for Postgres (no DB, nothing mocked inside dlt)."""
    import dlt

    monkeypatch.setattr(gmail, "_gmail_service", lambda _p: _FakeGmail(_POISONED))
    monkeypatch.setenv("DLT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GMAIL_TOKEN_PATH", "unused")
    monkeypatch.delenv("GMAIL_QUERY", raising=False)
    monkeypatch.delenv("GMAIL_MAX_RESULTS", raising=False)
    out = gmail.run(label_ids=["L"], destination=dlt.destinations.dummy(completed_prob=1.0))
    assert out["fetch"]["attempted"] == 3
    assert out["fetch"]["skipped"] == 1
    assert out["fetch"]["skipped_ids"] == ["msg-refused-0001"]
    assert gmail.beat_fetch_detail(out) == {"skipped": 1, "fetch_degraded": False}


def test_report_fetch_marks_the_work_row() -> None:
    """The core reports through `content_data.observe`; the host's sink is the work row."""
    with sink() as w:
        summary = gmail.report_fetch(_stats(6, 3))
    assert summary["degraded"] is True
    assert w.attrs["gmail_skipped"] == 3 and w.attrs["gmail_skipped_ids"] == ["m0", "m1", "m2"]
    assert w.attrs["degraded"] is True
    assert any(r.startswith("gmail_skipped_messages") for r in w.attrs["degraded_reasons"])


def test_report_fetch_below_the_fraction_counts_without_degrading() -> None:
    with sink() as w:
        gmail.report_fetch(_stats(50, 1))
    assert w.attrs["gmail_skipped"] == 1
    assert "degraded" not in w.attrs


def test_beat_detail_carries_the_skip_count() -> None:
    assert gmail.beat_fetch_detail({"fetch": _stats(50, 1).summary()}) == {"skipped": 1, "fetch_degraded": False}
    assert gmail.beat_fetch_detail({"labels": ["L"]}) == {"skipped": None, "fetch_degraded": None}
