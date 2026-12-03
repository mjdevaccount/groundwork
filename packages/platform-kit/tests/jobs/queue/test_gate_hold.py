"""The claim gate's verdict and the held-consumer re-labelling."""

from __future__ import annotations

import datetime as dt
from typing import Any

from platform_kit.jobs.queue.gate import GateState, plane, summarize
from platform_kit.jobs.queue.hold import HELD_WARN_S, apply_catching_up, apply_held

T = dt.datetime(2026, 9, 21, 14, 0, tzinfo=dt.UTC)


def _st(**kw: Any) -> GateState:
    base: dict[str, Any] = {"active": True, "effective": True, "reason": "deploy", "until": T, "set_by": "ci",
                            "set_at": T, "queued": 0, "running": 0}  # fmt: skip
    return GateState(**{**base, **kw})


def test_summarize_reads_ok_maintenance_and_a_lapsed_lease() -> None:
    assert summarize(None) == {"status": "ok", "active": False, "reason": None}
    held = summarize(_st(queued=3, running=1))
    assert held["status"] == "maintenance" and "3 queued behind it, waiting on 1 running" in held["reason"]
    bare = summarize(_st(reason="", set_by="", until=None))
    assert "no reason given" in bare["reason"] and "nothing queued yet" in bare["reason"] and bare["until"] is None
    lapsed = summarize(_st(effective=False))
    assert lapsed["status"] == "warn" and T.isoformat() in lapsed["reason"]
    assert "an unknown time" in summarize(_st(effective=False, set_at=None, set_by=""))["reason"]
    assert summarize(_st(active=False, effective=False))["status"] == "ok"


class _Session:
    def __init__(self) -> None:
        self.nested = 0

    def begin_nested(self) -> Any:
        outer = self

        class _Sp:
            async def __aenter__(self) -> None:
                outer.nested += 1

            async def __aexit__(self, *exc: object) -> bool:
                return False

        return _Sp()


async def test_plane_summarizes_inside_a_savepoint_and_never_raises() -> None:
    s = _Session()

    async def read(session: Any) -> GateState | None:
        return _st()

    async def broken(session: Any) -> GateState | None:
        raise LookupError("no table")

    assert (await plane(s, read))["status"] == "maintenance" and s.nested == 1
    assert await plane(s, broken) == {"status": "unknown", "active": None, "reason": "probe_error: LookupError"}


CONSUMERS = {"enrich": "enrich.drain"}


def _q(**kw: Any) -> dict[str, Any]:
    return {"name": "enrich", "status": "down", "reason": "stalled", "depth": 17, "oldest_age_s": 60, **kw}


def test_apply_held_softens_only_an_eligible_held_queue() -> None:
    qs = [_q(), _q(oldest_age_s=HELD_WARN_S), _q(status="ok"), _q(dead_letter=2), _q(reason="dead_letter"),
          _q(name="other"), _q(name="enrich")]  # fmt: skip
    apply_held(qs, {"enrich.drain": "budget spent"}, CONSUMERS)
    assert (qs[0]["status"], qs[0]["reason"], qs[0]["held"]) == ("maintenance", "held: budget spent", "budget spent")
    assert qs[1]["status"] == "warn" and qs[1]["reason"].startswith("held 30h: budget spent")
    assert [q["status"] for q in qs[2:6]] == ["ok", "down", "down", "down"]
    untouched = [_q()]
    apply_held(untouched, {}, CONSUMERS)
    assert untouched[0]["status"] == "down"


def test_apply_catching_up_needs_a_fresh_consumer_and_a_young_backlog() -> None:
    qs = [_q(reason="backlog"), _q(), _q(oldest_age_s=HELD_WARN_S), _q(status="ok"), _q(dead_letter=1),
          _q(reason="held: x"), _q(name="other")]  # fmt: skip
    apply_catching_up(qs, {"enrich.drain": 45.0}, CONSUMERS)
    assert qs[0]["status"] == "maintenance" and qs[0]["catching_up"] is True
    assert qs[0]["reason"] == "catching up: 17 left, consumer ran 45s ago"
    assert qs[1]["status"] == "maintenance"
    assert [q["status"] for q in qs[2:]] == ["down", "ok", "down", "down", "down"]
    stale = [_q()]
    apply_catching_up(stale, {"enrich.drain": 3600.0}, CONSUMERS)
    assert stale[0]["status"] == "down"
    unknown = [_q()]
    apply_catching_up(unknown, {}, CONSUMERS)
    assert unknown[0]["status"] == "down"
