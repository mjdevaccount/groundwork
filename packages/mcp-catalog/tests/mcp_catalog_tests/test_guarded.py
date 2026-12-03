"""`guarded` returns the outcome's exit code even when printing the outcome fails."""

from __future__ import annotations

import io
import sys

import pytest

from mcp_catalog import cli
from mcp_catalog.errors import EXIT_BLIND, EXIT_FINDINGS, Blind, Refused


class _Closed(io.TextIOWrapper):
    """A stream whose every write is a closed pipe."""

    def write(self, _s: str) -> int:
        raise BrokenPipeError(32, "Broken pipe")


def _raise(exc: Exception) -> int:
    raise exc


@pytest.mark.parametrize(
    ("exc", "rc"),
    [(Blind("x"), EXIT_BLIND), (Refused("x"), EXIT_FINDINGS), (RuntimeError("x"), EXIT_BLIND)],
)
def test_a_closed_pipe_does_not_change_the_exit_code(monkeypatch: pytest.MonkeyPatch, exc: Exception, rc: int) -> None:
    for attr in ("stdout", "stderr"):
        monkeypatch.setattr(sys, attr, _Closed(io.BytesIO(), encoding="utf-8"))
    assert cli.guarded(lambda: _raise(exc), "tool") == rc


def test_a_closed_stream_that_cannot_be_reconfigured_still_returns(monkeypatch: pytest.MonkeyPatch) -> None:
    closed = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
    closed.close()  # reconfigure() on a closed stream raises ValueError
    monkeypatch.setattr(sys, "stdout", closed)
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    assert cli.guarded(lambda: 0, "tool") == 0
    assert cli.guarded(lambda: _raise(Blind("x")), "tool") == EXIT_BLIND
