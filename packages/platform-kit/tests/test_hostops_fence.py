"""platform_kit.hostops.fence: the switch fails closed, every state x mode decides as documented (both
directions), and the record lands as served-shape counters and a push that never carries the text."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import pytest

from platform_kit import textfile
from platform_kit.hostops import fence as f

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path


def _open(_t: str) -> Mapping[str, Any]:
    return {"ok": True, "allowed": True}


def _closed(_t: str) -> Mapping[str, Any]:
    return {"ok": True, "allowed": False, "decision": {"reason": "window shut", "next_open_window": "later"}}


def _blind(_t: str) -> Mapping[str, Any]:
    return {"ok": False, "output": "policy unreadable"}


def _raises(_t: str) -> Mapping[str, Any]:
    raise RuntimeError("evaluator down")


def _odd(_t: str) -> Any:
    return ["not", "a", "mapping"]


@pytest.mark.parametrize(
    ("content", "want"),
    [
        (None, "observe"),  # missing file = the default
        (b"enforce\n", "enforce"),
        (b"off\n", "off"),
        (b"\xef\xbb\xbfobserve\n", "observe"),  # a BOM is not part of the value
        (b"# a comment\n\n  off  # trailing\n", "off"),
        (b"# only comments\n", "observe"),
        (b"enforec\n", "enforce"),  # a typo in the switch never opens it
        (b"OFF\n", "enforce"),
        (b"\xff\xfe\x00o", "enforce"),  # not UTF-8 = unreadable = enforce
    ],
)
def test_read_mode_fails_closed(tmp_path: Path, content: bytes | None, want: str) -> None:
    p = tmp_path / "fence.mode"
    if content is not None:
        p.write_bytes(content)
    assert f.read_mode(p) == want


def test_read_mode_unreadable_path_is_enforce(tmp_path: Path) -> None:
    assert f.read_mode(tmp_path) == "enforce"  # a directory: OSError, never the default


def _d(mode: str, ev: f.Evaluate, reason: str | None = None) -> f.Decision:
    return f.decide("/ops/exec", "adhoc", reason, mode=mode, evaluate=ev, label="the window", blind_what="the state")


def test_enforce_refuses_a_closed_fence_and_a_blind_one() -> None:
    d = _d("enforce", _closed)
    assert (d.run, d.status, d.outcome, d.state) == (False, 423, "refused", "fenced")
    assert d.body["fenced"] is True and d.body["next_open_window"] == "later"
    assert "the window is closed for tier 'adhoc' (window shut)" in d.body["output"]
    for ev in (_blind, _raises, _odd):
        d = _d("enforce", ev)
        assert (d.run, d.status, d.outcome, d.state) == (False, 503, "refused_blind", "blind"), ev
        assert d.body["blind"] is True and "could not determine the state" in d.body["output"]
    assert "evaluator down" in _d("enforce", _raises).body["output"]


def test_enforce_runs_when_open_and_a_reason_crosses_but_a_blank_does_not() -> None:
    assert _d("enforce", _open).outcome == "allowed" and _d("enforce", _open).run
    for ev in (_closed, _blind):
        d = _d("enforce", ev, "  disk full, cannot wait ")
        assert (d.run, d.outcome, d.reason) == (True, "crossed", "disk full, cannot wait")
    assert _d("enforce", _closed, "   ").run is False  # whitespace is not a reason


def test_observe_always_runs_and_says_what_it_would_have_done() -> None:
    assert [(_d("observe", ev).run, _d("observe", ev).outcome) for ev in (_open, _closed, _blind)] == [
        (True, "allowed"),
        (True, "would_refuse"),
        (True, "would_refuse_blind"),
    ]


def test_off_never_asks() -> None:
    asked: list[str] = []

    def ev(t: str) -> Mapping[str, Any]:
        asked.append(t)
        return _closed(t)

    d = _d("off", ev)
    assert (d.run, d.outcome, d.state, asked) == (True, "off", "skipped", [])


def test_recorder_writes_strict_counters_and_pushes_only_a_crossing(tmp_path: Path) -> None:
    sent: list[tuple[str, str]] = []
    r = f.Recorder(
        directory=tmp_path,
        name="app_fence.prom",
        prefix="app_fence",
        pager=lambda t, m: sent.append((t, m)),
        clock=lambda: 1_700_000_000.0,
    )
    secret = "PGPASSWORD=hunter2 psql -c 'select 1'"
    r.record(_d("enforce", _closed), "ls")
    r.record(_d("enforce", _closed), "ls")
    r.record(_d("enforce", _closed, "outage"), secret)
    body = (tmp_path / "app_fence.prom").read_text()
    assert textfile.malformed(body) == []
    rows = {(n, lab.get("outcome"), lab.get("route")): v for n, lab, v in textfile.parse(body)}
    assert rows[("app_fence_total", "refused", "/ops/exec")] == 2
    assert rows[("app_fence_total", "crossed", "/ops/exec")] == 1
    assert rows[("app_fence_last_decision_timestamp_seconds", None, "/ops/exec")] == 1_700_000_000
    assert len(sent) == 1 and "outage" in sent[0][1] and f.sha8(secret) in sent[0][1]
    assert "hunter2" not in sent[0][1] and "PGPASSWORD" not in sent[0][1]  # the push never carries the text


def test_recorder_never_raises_and_never_changes_the_verdict(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    def boom(_t: str, _m: str) -> None:
        raise OSError("pager down")

    r = f.Recorder(directory=tmp_path / "missing" / "dir", name="app_fence.prom", prefix="app_fence", pager=boom)
    d = _d("enforce", _closed, "outage")
    with caplog.at_level(logging.ERROR):
        r.record(d, "ls")
    assert d.run is True
    assert "counter not written" in caplog.text and "push FAILED" in caplog.text
    f.Recorder(directory=tmp_path, name="app_fence.prom", prefix="app_fence").record(d, "ls")  # no pager: fine


def test_the_audit_line_never_carries_the_text(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    secret = "PGPASSWORD=hunter2 psql"
    r = f.Recorder(directory=tmp_path, name="app_fence.prom", prefix="app_fence")
    with caplog.at_level(logging.WARNING):
        r.record(_d("observe", _closed), secret)
    assert f"sha8={f.sha8(secret)} len={len(secret)}" in caplog.text
    assert "hunter2" not in caplog.text and "PGPASSWORD" not in caplog.text
