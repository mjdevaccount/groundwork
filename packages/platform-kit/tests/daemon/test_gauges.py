"""daemon.gauges: a counter row is ADDED to, so a restart that counts again is an increase a reader sees.

Every refusal has an accepting twin: a guard only ever seen refusing may be refusing everything.
"""

from __future__ import annotations

import itertools
import threading

import pytest

from platform_kit.daemon.gauges import (
    Gauge,
    Increments,
    LabelCounter,
    Total,
    is_counter,
    series_key,
    shape_error,
    split_renderable,
)

EV = "svc_events_total"
LB = {"role": "packs", "event": "pack_failed"}


def _incs(inc: Increments, daemon: str, *gauges: Gauge) -> list[float | None]:
    rows, _ = inc.reserve(daemon, list(gauges))
    return [g.value for g in rows]


def _increase(series: list[float]) -> float:
    """What a counter reader's `increase()` sees: every rise, and a drop read as a reset from 0."""
    return sum(b - a if b >= a else b for a, b in itertools.pairwise(series))


def test_a_restart_that_counts_again_is_an_increase() -> None:
    """Process A counts 1, a restart, process B counts 1. SET, the row reads 1 then 1: no rise and no
    reset. ADDED, it reads 1 then 2."""
    row: list[float] = []
    for _process in ("A", "B"):
        inc = Increments()  # a new process: nothing landed
        (step,) = _incs(inc, "worker", Total(EV, 1.0, LB))
        assert step is not None
        row.append((row[-1] if row else 0.0) + step)
    assert row == [1.0, 2.0]
    assert _increase(row) == 1.0
    assert _increase([1.0, 1.0]) == 0.0, "the SET shape: what a reader used to see"


def test_a_restart_count_above_the_stored_value_is_counted_in_full() -> None:
    inc = Increments()
    _incs(inc, "d", Total(EV, 2.0, LB))
    inc.clear()
    assert _incs(inc, "d", Total(EV, 3.0, LB)) == [3.0]


def test_a_running_total_lands_as_the_increment_since_the_last_write() -> None:
    inc = Increments()
    assert _incs(inc, "d", Total(EV, 4.0, LB)) == [4.0]
    assert _incs(inc, "d", Total(EV, 6.0, LB)) == [2.0]
    assert _incs(inc, "d", Total(EV, 6.0, LB)) == [0.0], "a re-vouch moves the timestamp, never the count"
    assert _incs(inc, "d", Total(EV, 5.0, LB)) == [0.0], "an older reading written late adds nothing"
    assert _incs(inc, "d", Total(EV, 7.0, LB)) == [1.0]


def test_a_gauge_and_a_valueless_counter_pass_through_untouched() -> None:
    g, nan = Gauge("svc_tick_ts", 5.0), Total(EV, None, LB)
    assert _incs(Increments(), "d", g, g, nan) == [5.0, 5.0, None]


def test_keys_are_per_daemon_and_per_label_set_in_any_order() -> None:
    inc = Increments()
    assert _incs(inc, "a", Total(EV, 3.0, LB)) == [3.0]
    assert _incs(inc, "b", Total(EV, 3.0, LB)) == [3.0], "another daemon's row is another counter"
    assert _incs(inc, "a", Total(EV, 4.0, dict(reversed(list(LB.items()))))) == [1.0]
    assert series_key("a", Total(EV, 1.0, LB)) == series_key("a", Total(EV, 9.0, dict(reversed(list(LB.items())))))
    assert series_key("a", Gauge("svc_x", 1.0)) == ("a", "svc_x", "{}")


def test_a_failed_write_gives_its_counts_back_and_two_writers_never_add_one_count_twice() -> None:
    inc = Increments()
    _, first = inc.reserve("d", [Total(EV, 5.0, LB)])
    _, _second = inc.reserve("d", [Total(EV, 7.0, LB)])  # in flight together: 5, then 2 more
    inc.undo(first)  # the first write failed
    assert _incs(inc, "d", Total(EV, 7.0, LB)) == [5.0], "the failed write's 5 land with the next one"


def test_undo_of_a_forgotten_series_is_a_no_op() -> None:
    inc = Increments()
    _, taken = inc.reserve("d", [Total(EV, 5.0, LB)])
    inc.forget("d", [Total(EV, None, LB)])
    inc.undo(taken)
    assert _incs(inc, "d", Total(EV, 2.0, LB)) == [2.0]


def test_a_retired_series_starts_a_new_counter() -> None:
    inc = Increments()
    _incs(inc, "d", Total(EV, 3.0, LB))
    inc.forget("d", [Total(EV, None, LB)])
    assert _incs(inc, "d", Total(EV, 4.0, LB)) == [4.0]


def test_concurrent_reservations_add_each_count_once() -> None:
    inc, counter = Increments(), LabelCounter(EV, "event", ("x",))
    added: list[float] = []
    lock = threading.Lock()

    def work() -> None:
        for _ in range(200):
            (g,), _ = inc.reserve("d", [counter.count("r", "x")])
            with lock:
                added.append(g.value or 0.0)

    threads = [threading.Thread(target=work) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(added) == 800.0


def test_a_point_in_time_value_under_a_total_name_is_refused_at_construction() -> None:
    with pytest.raises(ValueError, match="is a `Total`"):
        Gauge("svc_queue_depth_total", 7.0)
    with pytest.raises(ValueError, match="must end '_total'"):
        Total("svc_queue_depth", 7.0)
    assert Gauge("svc_queue_depth", 7.0).value == 7.0, "a reading under a reading's name is fine"
    assert Total("svc_queue_depth_total", 7.0).value == 7.0


def test_a_label_counter_counts_per_role_and_value_and_clears() -> None:
    c = LabelCounter("svc_x_total", "kind", ("a", "b"))
    c.count("r", "a")
    g = c.count("r", "a")
    assert isinstance(g, Total)
    assert (g.name, g.value, g.labels) == ("svc_x_total", 2.0, {"role": "r", "kind": "a"})
    assert c.count("r", "b").value == 1.0
    assert c.count("q", "a").value == 1.0
    c.clear()
    assert c.count("r", "a").value == 1.0


def test_a_label_counter_refuses_a_value_outside_its_set_and_a_non_counter_name() -> None:
    with pytest.raises(ValueError, match="not one of"):
        LabelCounter("svc_x_total", "kind", ("a",)).count("r", "z")
    with pytest.raises(ValueError, match="_total"):
        LabelCounter("svc_events", "event", ("x",))
    assert is_counter(LabelCounter(EV, "event", ("x",)).name)


@pytest.mark.parametrize(
    ("daemon", "name", "labels", "why"),
    [
        ("d", "svc_x", {"k": "v"}, None),
        ("d", "svc:x_total", {}, None),
        ("d", "svc_x", "{}", "bad metric row"),
        ("d", "bad name", {}, "bad metric row"),
        ("bad-daemon", "svc_x", {}, "bad metric row"),
        ("d", "svc_x", {"bad-key": "v"}, "bad labels"),
        ("d", "svc_x", {"daemon": "v"}, "bad labels"),
    ],
)
def test_shape_error_names_what_cannot_render(daemon: str, name: str, labels: object, why: str | None) -> None:
    got = shape_error(daemon, name, labels)
    assert got is None if why is None else (got is not None and why in got)


def test_split_renderable_keeps_the_good_and_names_the_bad() -> None:
    good, refused = split_renderable("d", [Gauge("svc_x", 1.0), Gauge("bad name", 1.0), Total(EV, 1.0)])
    assert [g.name for g in good] == ["svc_x", EV]
    assert refused == ["bad metric row d/bad name"]
