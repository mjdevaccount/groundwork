"""The core's report hook (`content_data.observe`): the host installs a sink, the core reports to it.

The core imports no host, so a degraded marker or a note goes to whatever sink the host installed at
its composition root (say, at the import of its unit-of-work module). Proven both ways: with
a sink the report lands and the call says so (True); with none it is a no-op that SAYS so (False),
never a raise.
"""

from __future__ import annotations

from content_data import observe
from content_data_tests._fakes import RecordingSink, sink


def test_an_installed_sink_receives_both_reports() -> None:
    with sink() as s:
        assert observe.degraded("core: one doc skipped") is True
        assert observe.note(core_seen=3) is True
    assert s.attrs == {"degraded": True, "degraded_reasons": ["core: one doc skipped"], "core_seen": 3}


def test_without_a_sink_the_core_reports_nothing_and_does_not_raise() -> None:
    prev = observe.install(None)
    try:
        assert observe.degraded("lost") is False
        assert observe.note(x=1) is False
    finally:
        observe.install(prev)


def test_install_returns_the_previous_sink() -> None:
    first, second = RecordingSink(), RecordingSink()
    prev = observe.install(first)
    try:
        assert observe.install(second) is first
        observe.note(y=2)
        assert second.attrs == {"y": 2} and first.attrs == {}
    finally:
        observe.install(prev)
