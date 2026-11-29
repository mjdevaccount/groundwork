"""The general service platform, one subpackage per plane; every consumer fact is an argument.

Standard library only (import without an extra):

- `registry`: `Registry`, the duplicate-guarded spec table (`freeze()` after boot).
- `stamp`: canonical JSON fingerprints.
- `sqlkit`: table-name validation, one SAVEPOINT per fan-out member, jsonb text, the contention and
  wire-desync classifiers.
- `notify`: `Notifier.notify(Notice) -> Delivery`, the one push path (dedup, budget, record, never
  raises), with an in-memory fallback ledger; the push-quota policy reader, the sender registry and
  the `platform-kit-notify` CLI.
- `watch`: the watchdog plane (spec, runner, pager).
- `daemon.heartbeat`, `daemon.requeue`: the liveness file a healthcheck reads and its staleness
  check; a failed write batch put back, bounded.

Behind an extra:

- `[sql]`: `budget` (the shared Postgres rate window, on primitives-kit's error tree),
  `notify.ledger` and `watch.state` (the SQL stores over the consumer's tables).
- `[config]`: `config` (typed knobs with a class, a source and a fingerprint).
- `[service]`: `service` (the FastAPI composition root).
- `[plugins]`: `plugins` (the strict entry-point loader) and `testing.plugin_conformance`.
- `[alertmanager]`: `notify.alertmanager` (an Alertmanager night mute judged against the policy).
- `[daemon]`: `daemon.loop` (a run-loop behind an injected gate, capped backoff, a failure ceiling)
  and `daemon.contention` (a bounded full-jitter retry of a write on the contention class).
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

__all__ = ["__version__"]

#: What `__version__` reads when the package runs from a source checkout on `PYTHONPATH` with no
#: installed distribution (a shell library calling `python3 -S -P -m platform_kit.notify.cli`).
#: Never a release number: a reader that needs one installs the wheel.
UNINSTALLED = "0+uninstalled"

__version__: str  # declared for type checkers; the value comes from `__getattr__` below


def __getattr__(name: str) -> str:
    """Resolve `__version__` on first read, so importing the package never needs its metadata."""
    if name != "__version__":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    try:
        return version("platform-kit")
    except PackageNotFoundError:
        return UNINSTALLED
