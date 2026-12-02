"""platform_kit.notify.ntfy -- the push transport. No network: the server is an httpx.MockTransport.

Every hold has a posting twin: a transport only ever seen holding may be holding everything.
"""

from __future__ import annotations

import datetime as dt
import json
from typing import TYPE_CHECKING

import httpx
import pytest

from platform_kit.http import RequestCounter
from platform_kit.notify import Outcome, Transport, spool
from platform_kit.notify import policy as pol
from platform_kit.notify.ntfy import NtfyConfig, NtfyTransport

from .files import POLICY

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

DAY = dt.datetime(2026, 6, 15, 10, 0, tzinfo=dt.UTC)  # 12:00 in the fixture's night zone
NIGHT = dt.datetime(2026, 6, 15, 22, 30, tzinfo=dt.UTC)  # 00:30 there
P = pol.load(POLICY)


class Server:
    """A scripted ntfy: POST answers `post`, GET (the quota probe) answers `remaining`."""

    def __init__(self, post: int | Exception = 200, remaining: int | None = 200) -> None:
        self.post, self.remaining = post, remaining
        self.posts: list[httpx.Request] = []
        self.probes = 0

    def __call__(self, req: httpx.Request) -> httpx.Response:
        if req.method == "GET":
            self.probes += 1
            if self.remaining is None:
                return httpx.Response(500)
            return httpx.Response(200, json={"stats": {"messages_remaining": self.remaining}})
        self.posts.append(req)
        if isinstance(self.post, Exception):
            raise self.post
        return httpx.Response(self.post, text="nope")


def make(
    server: Server,
    state: Path | None,
    *,
    now: dt.datetime = DAY,
    counter: RequestCounter | None = None,
    **cfg: object,
) -> NtfyTransport:
    base: dict[str, object] = {
        "base_url": "https://push.example/",
        "topic": "ops",
        "publisher": "svc",
        "market_publisher": "svc-feed",
    }
    base.update(cfg)
    clock: Callable[[], dt.datetime] = lambda: now  # noqa: E731
    return NtfyTransport(
        NtfyConfig(state_dir=state, **base),  # type: ignore[arg-type]
        P,
        counter=counter,
        inner=httpx.MockTransport(server),
        now=clock,
    )


def test_is_a_pipeline_transport(tmp_path: Path) -> None:
    t: Transport = make(Server(), tmp_path)
    assert not t.disabled()


async def test_no_topic_is_disabled(tmp_path: Path) -> None:
    s = Server()
    assert await make(s, tmp_path, topic=" ").publish(title="t", body="b", severity="heads_up") == (
        Outcome.DISABLED,
        None,
    )
    assert s.posts == []


async def test_p2_by_day_posts_counts_and_ledgers(tmp_path: Path) -> None:
    s, counter = Server(), RequestCounter("svc_http_requests_total", "out")
    t = make(s, tmp_path, counter=counter, click_url="https://ui.example/x")
    got = await t.publish(
        title=f"ARMED {chr(0x00B7)} X",
        body=f"b {chr(0x2014)}",
        severity="heads_up",
        tags=["warning"],
        actions=["view, Open, https://ui.example"],
    )
    assert got == (Outcome.SENT, None)
    (req,) = s.posts
    assert str(req.url) == "https://push.example/ops"
    assert req.headers["Title"] == "ARMED - X" and req.headers["Priority"] == "4"
    assert req.headers["Tags"] == "warning" and req.headers["Click"] == "https://ui.example/x"
    assert req.headers["Actions"] == "view, Open, https://ui.example"
    assert req.content.decode("utf-8") == f"b {chr(0x2014)}"  # the body keeps its unicode
    assert spool.ledger_count(tmp_path, P, "svc", DAY) == 1
    assert counter.snapshot() == {("ntfy", "2xx"): 2}  # the quota probe and the post


async def test_p3_is_a_digest_line_and_posts_nothing(tmp_path: Path) -> None:
    s = Server()
    assert await make(s, tmp_path).publish(title="T", body="line\nmore", severity="fyi") == (Outcome.DIGEST, None)
    assert s.posts == []
    assert (tmp_path / P.digest_file).read_text(encoding="utf-8") == f"12:00 T{spool.DIGEST_SEP}line\n"


async def test_p3_without_a_state_dir_posts_low(tmp_path: Path) -> None:
    s = Server()
    assert (await make(s, None).publish(title="T", body="b", severity="fyi"))[0] is Outcome.SENT
    assert s.posts[0].headers["Priority"] == "2"
    s2 = Server()
    assert (await make(s2, tmp_path / "absent").publish(title="T", body="b", severity="fyi"))[0] is Outcome.SENT


async def test_p1_rides_the_urgent_topic_at_night_and_is_never_held(tmp_path: Path) -> None:
    s = Server(remaining=0)
    assert (await make(s, tmp_path, now=NIGHT).publish(title="T", body="b", severity="fyi", tier="p1"))[
        0
    ] is Outcome.SENT
    assert str(s.posts[0].url) == "https://push.example/ops-p1" and s.posts[0].headers["Priority"] == "5"
    s2 = Server()
    await make(s2, tmp_path, topic_urgent="wake").publish(title="T", body="b", severity="fyi", tier="p1")
    assert str(s2.posts[0].url) == "https://push.example/wake"


async def test_p2_at_night_goes_to_the_night_spool(tmp_path: Path) -> None:
    s = Server()
    got = await make(s, tmp_path, now=NIGHT).publish(title="T", body="b", severity="heads_up", tags=["a", "b"])
    assert got == (Outcome.SPOOLED_NIGHT, None)
    assert s.posts == []
    (f,) = (tmp_path / P.deferred_dir).glob("*.msg")
    assert spool.read_msg(f, with_topic=False) == spool.SpooledPush("T", "4", "a,b", "00:30", "b")


async def test_p2_at_night_without_a_state_dir_posts(tmp_path: Path) -> None:
    s = Server()
    assert (await make(s, None, now=NIGHT).publish(title="T", body="b", severity="heads_up"))[0] is Outcome.SENT


async def test_a_failed_night_spool_is_judged_as_a_push(tmp_path: Path) -> None:
    (tmp_path / P.deferred_dir).write_text("a file, not a dir", encoding="utf-8")
    (tmp_path / "digest").write_text("blocks the digest too", encoding="utf-8")
    t = make(Server(), tmp_path, now=NIGHT)
    assert (await t.publish(title="T", body="b", severity="heads_up"))[0] is Outcome.SENT
    assert t.stats["spool_write_failed"] == 1


async def test_market_push_never_defers_and_rides_its_own_topic(tmp_path: Path) -> None:
    s = Server()
    t = make(s, tmp_path, now=NIGHT, topic_market="feed")
    assert (await t.publish(title="T", body="b", severity="heads_up", market=True))[0] is Outcome.SENT
    assert str(s.posts[0].url) == "https://push.example/feed"
    assert spool.ledger_count(tmp_path, P, "svc-feed", NIGHT) == 1


async def test_the_publisher_cap_holds_to_the_digest(tmp_path: Path) -> None:
    for _ in range(P.cap):
        spool.ledger_add(tmp_path, P, "svc", "4", DAY)
    s = Server()
    got = await make(s, tmp_path).publish(title="T", body="b", severity="heads_up")
    assert got == (Outcome.HELD_RESERVE, f"publisher cap {P.cap} reached")
    assert s.posts == []
    assert "[not pushed: svc: daily cap" in (tmp_path / P.digest_file).read_text(encoding="utf-8")


async def test_the_reserve_holds_and_one_probe_serves_a_burst(tmp_path: Path) -> None:
    s = Server(remaining=P.reserve)
    t = make(s, tmp_path)
    for _ in range(3):
        assert await t.publish(title="T", body="b", severity="heads_up") == (
            Outcome.HELD_RESERVE,
            f"quota reserve, {P.reserve} left",
        )
    assert s.probes == 1 and s.posts == []


async def test_the_reserve_posts_above_it(tmp_path: Path) -> None:
    s = Server(remaining=P.reserve + 1)
    assert (await make(s, tmp_path).publish(title="T", body="b", severity="heads_up"))[0] is Outcome.SENT


async def test_a_hold_with_nowhere_to_land_posts(tmp_path: Path) -> None:
    (tmp_path / "digest").write_text("not a dir", encoding="utf-8")
    t = make(Server(remaining=0), tmp_path)
    assert (await t.publish(title="T", body="b", severity="heads_up"))[0] is Outcome.SENT
    assert t.stats["spool_write_failed"] == 1


async def test_a_blind_probe_fails_open_and_is_counted(tmp_path: Path) -> None:
    t = make(Server(remaining=None), tmp_path)
    assert (await t.publish(title="T", body="b", severity="heads_up"))[0] is Outcome.SENT
    assert t.stats["quota_probe_blind"] == 1
    lines = t.render_lines("svc_ntfy_degraded_total")
    assert lines[-1] == 'svc_ntfy_degraded_total{event="quota_probe_blind"} 1'


def test_render_lines_is_empty_until_something_degraded(tmp_path: Path) -> None:
    assert make(Server(), tmp_path).render_lines("m") == []


async def test_an_unreadable_ledger_counts_as_zero(tmp_path: Path) -> None:
    (tmp_path / P.ledger_rel("svc", DAY)).mkdir(parents=True)  # the file is a dir: blind
    t = make(Server(), tmp_path)
    assert (await t.publish(title="T", body="b", severity="heads_up"))[0] is Outcome.SENT
    assert t.stats["ledger_write_failed"] == 1


@pytest.mark.parametrize("fault", [httpx.ConnectError("refused"), 503])
async def test_network_down_or_5xx_spools_for_the_drain(tmp_path: Path, fault: int | Exception) -> None:
    t = make(Server(post=fault), tmp_path)
    outcome, detail = await t.publish(title="T", body="b", severity="heads_up", tags=["x"])
    assert outcome is Outcome.SPOOLED_RETRY and detail is not None and "spooled for the drain" in detail
    (f,) = (tmp_path / P.undelivered_dir).glob("*.msg")
    assert spool.read_msg(f, with_topic=True) == spool.SpooledPush("T", "4", "x", "12:00", "b", topic="ops")


@pytest.mark.parametrize(
    ("kw", "why"), [({"market": True}, "market push"), ({"actions": ["view, A, https://a.example"]}, "action buttons")]
)
async def test_unspoolable_pushes_fail_and_say_why(tmp_path: Path, kw: dict[str, object], why: str) -> None:
    t = make(Server(post=httpx.ConnectError("refused")), tmp_path)
    outcome, detail = await t.publish(title="T", body="b", severity="heads_up", **kw)  # type: ignore[arg-type]
    assert outcome is Outcome.FAILED and detail == f"ConnectError: refused -> not spooled ({why})"


async def test_no_writable_spool_fails(tmp_path: Path) -> None:
    t = make(Server(post=httpx.ConnectError("refused")), None)
    outcome, detail = await t.publish(title="T", body="b", severity="heads_up")
    assert outcome is Outcome.FAILED and detail is not None and detail.endswith("not spooled (no writable spool)")


async def test_a_broken_undelivered_spool_is_counted(tmp_path: Path) -> None:
    (tmp_path / P.undelivered_dir).write_text("not a dir", encoding="utf-8")
    t = make(Server(post=httpx.ConnectError("refused")), tmp_path)
    assert (await t.publish(title="T", body="b", severity="heads_up"))[0] is Outcome.FAILED
    assert t.stats["spool_write_failed"] == 1


@pytest.mark.parametrize("fault", [429, 400, httpx.TooManyRedirects("loop")])
async def test_a_4xx_or_a_non_transport_error_fails_without_spooling(tmp_path: Path, fault: int | Exception) -> None:
    t = make(Server(post=fault), tmp_path)
    assert (await t.publish(title="T", body="b", severity="heads_up"))[0] is Outcome.FAILED
    assert not (tmp_path / P.undelivered_dir).exists()


def test_tier_for_and_the_maps_are_the_consumers(tmp_path: Path) -> None:
    t = make(Server(), tmp_path, severity_tiers={"page": "p1"}, priorities={"page": "5"})
    assert t.tier_for("page", None) == "p1"
    assert t.tier_for("unknown", None) == "p3"
    assert t.tier_for("page", "p2") == "p2"


def test_the_fixture_policy_is_what_these_tests_assume() -> None:
    raw = json.loads(POLICY.read_text(encoding="utf-8"))
    assert raw["night"]["tz"] == "Europe/Berlin" and raw["night"]["start_hour"] == 22


async def test_the_default_clock_is_utc_now(tmp_path: Path) -> None:
    cfg = NtfyConfig(
        base_url="https://push.example", topic="ops", publisher="svc", market_publisher="f", state_dir=tmp_path
    )
    t = NtfyTransport(cfg, P, inner=httpx.MockTransport(Server()))
    assert (await t.publish(title="T", body="b", severity="fyi"))[0] is Outcome.DIGEST


async def test_a_malformed_probe_answer_is_blind(tmp_path: Path) -> None:
    def server(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"stats": {}}) if req.method == "GET" else httpx.Response(200)

    t = NtfyTransport(
        NtfyConfig(
            base_url="https://push.example", topic="ops", publisher="svc", market_publisher="f", state_dir=tmp_path
        ),
        P,
        inner=httpx.MockTransport(server),
        now=lambda: DAY,
    )
    assert (await t.publish(title="T", body="b", severity="heads_up"))[0] is Outcome.SENT
    assert t.stats["quota_probe_blind"] == 1
