"""`pr-events`: watch repositories' open pull requests, one stdout line per event, each said once.

    pr-events --repos owner/a,owner/b [--interval 90] [--once] [--queue-repos owner/a]
              [--updater pr-autoupdate.yml ...] [--flag-label queued ...]

Lines are `engine.Event`s (`RED owner/a#12 @1a2b3c4d BLOCKED fail=unit`). Exit 0 after `--once` or
an interrupt; exit 2 on a usage error or a crash, and a crash first prints `BLIND pr-events crashed:
<type>: <words>` on stdout, where the watch's reader is looking: a crashed watcher never goes quiet.
"""

from __future__ import annotations

import argparse
import sys
import time
from typing import TYPE_CHECKING

from pr_events import engine, gh

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from pr_events.query import Reader

__all__ = ["entry", "main"]

EXIT_OK = 0
EXIT_BLIND = 2


def _slugs(text: str | None) -> list[str]:
    return [s.strip() for s in (text or "").split(",") if s.strip()]


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="pr-events", description=(__doc__ or "").split("\n", 1)[0])
    ap.add_argument("--repos", required=True, help="comma list of owner/name slugs")
    ap.add_argument("--interval", type=float, default=90.0, help="seconds between reads (default 90)")
    ap.add_argument("--once", action="store_true", help="one pass (every current event), then exit")
    ap.add_argument(
        "--queue-repos", default="", help="comma list of the slugs a merge queue lands (BEHIND is silent there)"
    )
    ap.add_argument(
        "--updater",
        action="append",
        help="a workflow file that updates PR branches when on the default branch (default pr-autoupdate.yml)",
    )
    ap.add_argument("--flag-label", action="append", default=[], help="a label named in an event's detail")
    return ap


def main(
    argv: Sequence[str] | None = None,
    *,
    read: Reader = gh.graphql,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Run the watch.

    Args:
        argv: the arguments (default `sys.argv[1:]`).
        read: the GraphQL reader.
        sleep: waits between reads.

    Returns:
        The exit code.
    """
    try:
        a = _parser().parse_args(argv)
    except SystemExit as e:
        return EXIT_OK if e.code == 0 else EXIT_BLIND
    queue = set(_slugs(a.queue_repos))
    try:
        watch = engine.Watch(
            _slugs(a.repos),
            read,
            lambda slug: slug in queue,
            updaters=a.updater if a.updater is not None else ("pr-autoupdate.yml",),
            flag_labels=a.flag_label,
        )
    except ValueError as e:
        print(f"pr-events: {e}", file=sys.stderr)
        return EXIT_BLIND
    try:
        while True:
            for event in watch.tick():
                print(event, flush=True)
            if a.once:
                return EXIT_OK
            sleep(a.interval)
    except KeyboardInterrupt:
        return EXIT_OK
    except Exception as e:  # a crashed watcher must say so where it is read, never go quiet
        print(f"BLIND pr-events crashed: {type(e).__name__}: {str(e)[:120]}", flush=True)
        return EXIT_BLIND


def entry() -> None:
    """The console script."""
    sys.exit(main())


if __name__ == "__main__":
    entry()
