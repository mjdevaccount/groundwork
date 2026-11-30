"""`FakeEngine` and `EngineConformance`: the job-engine port's in-memory engine and its contract suite.

A consumer tests code that reads an `Engine` against `FakeEngine`; an adapter proves it keeps the
port's contract by subclassing `EngineConformance` (a mixin, collected only through a `Test...`
subclass) and supplying `engine(world)`: an engine that answers from the given `World`. The same
suite runs against `FakeEngine` in this package, so the fake cannot drift from the real adapter.

    class TestMyEngine(EngineConformance):
        def engine(self, world: World) -> Engine:
            return MyEngine(...serving world...)

Stdlib only; pytest is not imported (the checks are plain asserts and `raises_blind`).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import TypeVar

from ..jobs import BlindReason, Engine, EngineBlind, LiveSchedule, Run, Runnable, ScheduleSpec, exact_path

__all__ = ["EngineConformance", "FakeEngine", "World", "raises", "sample_world"]

E = TypeVar("E", bound=BaseException)


@dataclass
class World:
    """What an engine holds: its schedules, deployed runnables (with their `inputs`), finished runs,
    stored results and version. `blind` makes every read raise `EngineBlind(blind)`."""

    schedules: list[LiveSchedule] = field(default_factory=list)
    runnables: list[Runnable] = field(default_factory=list)
    runs: list[Run] = field(default_factory=list)
    results: Mapping[str, object] = field(default_factory=dict)
    version: str = "v0.0.0"
    blind: BlindReason | None = None


class FakeEngine:
    """An `Engine` that answers from a `World`, with the port's filtering and ordering rules."""

    def __init__(self, world: World | None = None) -> None:
        self.world: World = world or World()

    def _check(self) -> None:
        if self.world.blind is not None:
            raise EngineBlind(self.world.blind, "the fake engine was set blind")

    def schedules(self) -> list[LiveSchedule]:
        self._check()
        return list(self.world.schedules)

    def schedule(self, path: str) -> ScheduleSpec:
        self._check()
        for s in self.world.schedules:
            if s.path == path:
                return s.spec if s.spec.args is not None else replace(s.spec, args={})
        raise EngineBlind("not_found", f"no schedule {path}")

    def runnables(self) -> list[Runnable]:
        self._check()
        return sorted((replace(r, inputs=None) for r in self.world.runnables), key=lambda r: (r.path, not r.is_flow))

    def runnable(self, path: str, *, is_flow: bool) -> Runnable:
        self._check()
        for r in self.world.runnables:
            if r.path == path and r.is_flow == is_flow:
                return r
        raise EngineBlind("not_found", f"no {'flow' if is_flow else 'script'} {path}")

    def runs(
        self,
        *,
        since: datetime,
        schedule: str | None = None,
        runnable: str | None = None,
        top_level: bool = True,
    ) -> list[Run]:
        self._check()
        if since.utcoffset() is None:
            raise ValueError("since must carry a timezone")
        exact_path("schedule", schedule)
        exact_path("runnable", runnable)
        keep = [
            r
            for r in self.world.runs
            if r.started_at is not None
            and r.started_at > since
            and (schedule is None or r.schedule == schedule)
            and (runnable is None or r.runnable == runnable)
            and (not top_level or r.parent is None)
        ]
        return sorted(keep, key=lambda r: r.started_at or since, reverse=True)

    def result(self, run_id: str) -> object:
        self._check()
        if run_id not in self.world.results:
            raise EngineBlind("not_found", f"no run {run_id}")
        return self.world.results[run_id]

    def version(self) -> str:
        self._check()
        return self.world.version


_T0 = datetime(2026, 1, 5, 12, 0, tzinfo=UTC)


def _spec(path: str, *, enabled: bool = True, args: Mapping[str, object] | None = None) -> ScheduleSpec:
    return ScheduleSpec(path, f"f/demo/{path.rsplit('/', 1)[-1]}", True, "0 0 * * * *", "UTC", enabled, args)


def _run(n: int, *, schedule: str | None = "f/demo/a", parent: str | None = None, started: bool = True) -> Run:
    at = _T0 + timedelta(minutes=n)
    return Run(
        id=f"run-{n}",
        state="success" if n % 2 else "failure",
        created_at=at,
        runnable=f"f/demo/{(schedule or 'f/demo/a').rsplit('/', 1)[-1]}",
        schedule=schedule,
        parent=parent,
        started_at=at if started else None,
        ended_at=at + timedelta(seconds=5) if started else None,
    )


def sample_world() -> World:
    """A small world every conformance check reads: three schedules (one queued, one disabled, one
    enabled but paused with nothing queued), four runnables (a flow and a script sharing a path, one
    flow declaring no inputs, one whose engine stored no schema), five runs (one a child step, one
    never started), one stored result."""
    return World(
        schedules=[
            LiveSchedule(_spec("f/demo/a", args={"n": 1}), next_at=_T0 + timedelta(hours=1)),
            LiveSchedule(_spec("f/demo/b", enabled=False)),
            LiveSchedule(_spec("f/demo/c"), paused_until=_T0 + timedelta(days=3650)),
        ],
        runnables=[
            Runnable("f/demo/a", True, _T0 - timedelta(days=1), {"n": {"type": "integer", "default": 1}}),
            Runnable("f/demo/a", False, _T0 - timedelta(days=2), {"x": {"type": "string"}}),
            Runnable("f/demo/b", True, _T0 - timedelta(days=3), {}),
            Runnable("f/demo/c", True, None, None),
        ],
        runs=[
            _run(1),
            _run(2, schedule="f/demo/b"),
            _run(3),
            _run(4, parent="run-3"),
            _run(5, started=False),
        ],
        results={"run-1": {"ok": True}},
        version="v1.2.3",
    )


def raises(kind: type[E], call: Callable[[], object]) -> E:  # noqa: UP047 -- the 3.11 floor
    """The `kind` exception `call()` raised; AssertionError when it raised none (pytest-free)."""
    try:
        call()
    except kind as e:
        return e
    raise AssertionError(f"{kind.__name__} not raised")


class EngineConformance:
    """Mixin: the port's contract. Not collected by itself (no `Test` prefix)."""

    def engine(self, world: World) -> Engine:  # pragma: no cover - supplied by the subclass
        raise NotImplementedError

    def test_is_an_engine(self) -> None:
        assert isinstance(self.engine(World()), Engine)

    def test_schedules_round_trip(self) -> None:
        """Every field as the world holds it, except `args`, which an engine may not report
        (`None`, unknown) but never reports wrong. The pause of an enabled schedule with nothing
        queued is reported: it is what tells a paused schedule from a silent one."""
        world = sample_world()
        got = sorted(self.engine(world).schedules(), key=lambda s: s.path)
        assert [s.path for s in got] == [s.path for s in world.schedules]
        for g, w in zip(got, world.schedules, strict=True):
            assert g.spec.args is None or g.spec.args == w.spec.args, g.path
            assert replace(g, spec=replace(g.spec, args=w.spec.args)) == w, g.path

    def test_no_schedules_is_an_empty_list(self) -> None:
        assert self.engine(World()).schedules() == []

    def test_one_schedule_carries_its_args(self) -> None:
        """`schedule(path)` reads `args`; a schedule with none reads `{}` (known empty), never `None`."""
        engine = self.engine(sample_world())
        assert engine.schedule("f/demo/a") == sample_world().schedules[0].spec
        assert engine.schedule("f/demo/b").args == {}
        self.raises_blind("not_found", lambda: engine.schedule("f/demo/missing"))

    def test_runnables_are_every_deployed_one_inputs_unread(self) -> None:
        got = self.engine(sample_world()).runnables()
        assert [(r.path, r.is_flow) for r in got] == [
            ("f/demo/a", True),
            ("f/demo/a", False),
            ("f/demo/b", True),
            ("f/demo/c", True),
        ]
        want = {(r.path, r.is_flow): r for r in sample_world().runnables}
        for r in got:
            assert r.inputs is None, r.path
            assert replace(r, inputs=want[r.path, r.is_flow].inputs) == want[r.path, r.is_flow]

    def test_one_runnable_carries_its_inputs(self) -> None:
        engine = self.engine(sample_world())
        world = sample_world()
        assert engine.runnable("f/demo/a", is_flow=True) == world.runnables[0]
        assert engine.runnable("f/demo/a", is_flow=False) == world.runnables[1]
        assert engine.runnable("f/demo/b", is_flow=True).inputs == {}
        assert engine.runnable("f/demo/c", is_flow=True).inputs is None
        self.raises_blind("not_found", lambda: engine.runnable("f/demo/b", is_flow=False))

    def test_runs_filter_by_runnable(self) -> None:
        engine = self.engine(sample_world())
        assert [r.id for r in engine.runs(since=_T0, runnable="f/demo/b")] == ["run-2"]
        assert [r.id for r in engine.runs(since=_T0, runnable="f/demo/a")] == ["run-3", "run-1"]
        assert engine.runs(since=_T0, runnable="f/demo/a", schedule="f/demo/b") == []

    def test_runs_are_started_after_since_newest_first_top_level(self) -> None:
        got = self.engine(sample_world()).runs(since=_T0)
        assert [r.id for r in got] == ["run-3", "run-2", "run-1"]

    def test_runs_since_is_exclusive(self) -> None:
        got = self.engine(sample_world()).runs(since=_T0 + timedelta(minutes=2))
        assert [r.id for r in got] == ["run-3"]

    def test_runs_filter_by_schedule(self) -> None:
        got = self.engine(sample_world()).runs(since=_T0, schedule="f/demo/b")
        assert [r.id for r in got] == ["run-2"]

    def test_runs_include_child_steps_when_asked(self) -> None:
        got = self.engine(sample_world()).runs(since=_T0, top_level=False)
        assert [r.id for r in got] == ["run-4", "run-3", "run-2", "run-1"]
        assert got[0].parent == "run-3"

    def test_runs_round_trip_every_field(self) -> None:
        world = sample_world()
        got = {r.id: r for r in self.engine(world).runs(since=_T0, top_level=False)}
        assert got == {r.id: r for r in world.runs if r.started_at is not None}

    def test_a_naive_since_is_refused(self) -> None:
        engine = self.engine(World())
        raises(ValueError, lambda: engine.runs(since=datetime(2026, 1, 1)))  # noqa: DTZ001 - the naive case

    def test_a_path_filter_names_one_exact_path(self) -> None:
        """`,` and a leading `!` would widen or invert an engine's list filter; `""` would drop it."""
        engine = self.engine(sample_world())
        for bad in ("f/demo/a,f/demo/b", "!f/demo/a", ""):
            raises(ValueError, partial(engine.runs, since=_T0, schedule=bad))
            raises(ValueError, partial(engine.runs, since=_T0, runnable=bad))

    def test_result_and_a_missing_result(self) -> None:
        engine = self.engine(sample_world())
        assert engine.result("run-1") == {"ok": True}
        self.raises_blind("not_found", lambda: engine.result("run-404"))

    def test_version(self) -> None:
        assert self.engine(sample_world()).version() == "v1.2.3"

    def test_a_blind_engine_raises_on_every_read(self) -> None:
        engine = self.engine(World(blind="unreachable"))
        self.raises_blind("unreachable", engine.schedules)
        self.raises_blind("unreachable", lambda: engine.schedule("f/demo/a"))
        self.raises_blind("unreachable", engine.runnables)
        self.raises_blind("unreachable", lambda: engine.runnable("f/demo/a", is_flow=True))
        self.raises_blind("unreachable", lambda: engine.runs(since=_T0))
        self.raises_blind("unreachable", lambda: engine.result("run-1"))
        self.raises_blind("unreachable", engine.version)

    @staticmethod
    def raises_blind(reason: BlindReason, call: Callable[[], object]) -> None:
        """Assert `call()` raises `EngineBlind` with `reason`."""
        got = raises(EngineBlind, call).reason
        assert got == reason, f"blind for {got!r}, expected {reason!r}"
