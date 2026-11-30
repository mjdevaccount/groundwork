"""The fake engine keeps the port's contract (the same suite the Windmill adapter runs), and the
suite's own assertions fire when an engine breaks it."""

from __future__ import annotations

import pytest

from platform_kit.jobs import Engine, EngineBlind
from platform_kit.testing.jobs import EngineConformance, FakeEngine, World, raises


class TestFakeEngine(EngineConformance):
    def engine(self, world: World) -> Engine:
        return FakeEngine(world)


def test_a_fake_engine_starts_empty() -> None:
    assert FakeEngine().schedules() == []


def test_raises_fires_when_nothing_is_raised() -> None:
    with pytest.raises(AssertionError, match="ValueError not raised"):
        raises(ValueError, lambda: None)


def test_raises_blind_fires_on_the_wrong_reason() -> None:
    def call() -> object:
        raise EngineBlind("auth")

    with pytest.raises(AssertionError, match="blind for 'auth', expected 'unreachable'"):
        EngineConformance.raises_blind("unreachable", call)
