"""`pr-events`: watch repositories' open pull requests, one stdout line per event, each said once.

    pr-events (--repos owner/a,owner/b | --search "is:open is:pr user:owner") [--interval 90] [--once | --board]
              [--queue-repos owner/a ...] [--updater pr-autoupdate.yml ...] [--flag-label queued ...]
              [--page 50] [--stale-after 60] [--restate 4] [--bot renovate ...] [--urgent VERDICT ...]
              [--no-stale]

`--search` is ONE read per tick for every repository the search matches; `--repos` reads each
repository on its own. Lines are `engine.Event`s (`RED owner/a#12 @1a2b3c4d BLOCKED fail=unit`),
written so that no check name can stop the watch (a character the console cannot encode is escaped,
never an error). What the reads cost (`engine.Watch.usage`) goes to stderr after the first pass and
then once an hour. `--board` reads once and prints every open PR, one `engine.Row` each
(`owner/a#12 GREEN age 2.0h moved 45m ago ci SUCCESS: ...`), instead of the events.

Exit codes: 0 after an interrupt, or after a `--once` or `--board` pass that read every repository in full; 2 on
a usage error, a crash, or a `--once` pass that left a repository BLIND (it did not finish looking).
A crash first prints `BLIND pr-events crashed: <type>: <words>` on stdout, where the watch's reader is
looking: a crashed watcher never goes quiet.
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import timedelta
from typing import TYPE_CHECKING

from pr_events import engine, gh, query, stale

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from pr_events.query import Reader

__all__ = ["entry", "main"]

EXIT_OK = 0
EXIT_BLIND = 2
#: Seconds between two usage lines on stderr.
USAGE_EVERY = 3600.0


def _slugs(text: str | None) -> list[str]:
    return [s.strip() for s in (text or "").split(",") if s.strip()]


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="pr-events", description=(__doc__ or "").split("\n", 1)[0])
    ap.add_argument("--repos", default="", help="comma list of owner/name slugs, each read on its own")
    ap.add_argument("--search", default="", help='one GitHub search for every repository ("is:open is:pr user:x")')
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
    ap.add_argument("--page", type=int, default=query.PR_PAGE, help=f"open PRs per read (default {query.PR_PAGE})")
    ap.add_argument("--stale-after", type=float, default=60.0, help="minutes still before STALE (default 60)")
    ap.add_argument("--restate", type=float, default=4.0, help="hours before a STALE PR is said again (default 4)")
    ap.add_argument("--bot", action="append", default=[], help="an author whose own pushes are not progress")
    ap.add_argument("--urgent", action="append", default=[], help="a verdict STALE says at first sight")
    ap.add_argument("--board", action="store_true", help="one read: every open PR, one line each, then exit")
    ap.add_argument("--no-stale", action="store_true", help="never say STALE")
    return ap


def _escaping_stdout() -> None:
    """A check name the console's encoding cannot spell (cp1252 and an emoji) is escaped, not fatal."""
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if callable(reconfigure):
        reconfigure(errors="backslashreplace")


def _board(watch: engine.Watch) -> int:
    """One read, then every open PR (and any BLIND) on stdout."""
    for event in watch.tick():
        if event.kind == "BLIND":
            print(event, flush=True)
    for row in watch.board():
        print(row, flush=True)
    print(f"pr-events usage: {watch.usage()}", file=sys.stderr, flush=True)
    return EXIT_BLIND if watch.blind else EXIT_OK


def main(
    argv: Sequence[str] | None = None,
    *,
    read: Reader = gh.graphql,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> int:
    """Run the watch.

    Args:
        argv: the arguments (default `sys.argv[1:]`).
        read: the GraphQL reader.
        sleep: waits between reads.
        monotonic: the clock the hourly usage line keeps.

    Returns:
        The exit code.
    """
    try:
        a = _parser().parse_args(argv)
    except SystemExit as e:
        return EXIT_OK if e.code == 0 else EXIT_BLIND
    repos = _slugs(a.repos)
    # GitHub slugs are case-insensitive; a queue slug the watch does not read is a typo, refused
    queue = {s.lower() for s in _slugs(a.queue_repos)}
    unknown = sorted(queue - {r.lower() for r in repos}) if not a.search else []
    try:
        if unknown:
            raise ValueError(f"--queue-repos names a repository --repos does not: {', '.join(unknown)}")
        rules = None
        if not a.no_stale:
            after, again = timedelta(minutes=a.stale_after), timedelta(hours=a.restate)
            rules = stale.Stale(after=after, restate=again, bots=frozenset(a.bot), urgent=frozenset(a.urgent))
        watch = engine.Watch(
            repos,
            read,
            lambda slug: slug.lower() in queue,
            search=a.search.strip(),
            updaters=a.updater if a.updater is not None else ("pr-autoupdate.yml",),
            flag_labels=a.flag_label,
            page=a.page,
            stale=rules,
        )
    except ValueError as e:
        print(f"pr-events: {e}", file=sys.stderr)
        return EXIT_BLIND
    _escaping_stdout()
    said_usage = -USAGE_EVERY
    try:
        if a.board:
            return _board(watch)
        while True:
            for event in watch.tick():
                print(event, flush=True)
            if monotonic() - said_usage >= USAGE_EVERY:
                said_usage = monotonic()
                print(f"pr-events usage: {watch.usage()}", file=sys.stderr, flush=True)
            if a.once:
                return EXIT_BLIND if watch.blind else EXIT_OK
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
