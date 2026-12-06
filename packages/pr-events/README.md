# pr-events

The events a GitHub pull request shows at its head, each said **once per (PR, head SHA)**:

| Event | When |
| --- | --- |
| `RED` | the PR's **own** checks failed at its head. A merge queue's checks are never the PR's red. |
| `CONFLICT` | `mergeable == CONFLICTING`: no queue resolves it, someone merges the base in. |
| `BEHIND` | only where nothing updates the repository's branches (no merge queue, no updater workflow): there BEHIND is stuck. Where something does, it is the queue's normal state, and silent. |
| `GONE` | the PR left the open list (merged or closed). A PR turned into a draft is still open. |
| `BLIND` | a repository's read failed (any page of it), or its open list was still truncated after `max_pages` pages. Said once per streak, with the reader's own words; the repository's PRs are carried from the last full read, so a blind read never reports every PR as `GONE`. |

A push is a new head and may say an event again; the same head never does, whatever its merge state
does in between. The memory is one entry per open PR (its head and the kinds said there): a new head
replaces it and `GONE` drops it, so a long-running watch does not grow with pushes.

## Queue machinery is not the PR's red

A merge queue posts check runs on the head it holds: Mergify's queue rules
(`Rule: ... (queue)`, `Mergify Merge Queue`, `Summary`), or an auto-update workflow that merges the
base into armed branches. Their verdict is on the queue (a batch draft that broke, a superseded
update), and GitHub rolls them into the same `statusCheckRollup` as the PR's own checks.
`pr_events.checks` tells them apart:

- by the **app** that posted the run (`mergify`),
- by the **workflow file** the run belongs to (`pr-autoupdate.yml`, `pr-autoupdate-self.yml`),
- by **name** only when the payload names no app at all: a run whose app is known and is not a
  queue app is never machinery, whatever it is called.

All three are configurable (`checks.Machinery`). A truncated check list (`rows()` is `None`) is
unreadable, never green: with a failing rollup it is `RED` with the list named unreadable.

```python
from pr_events import checks

checks.failing_names(head_commit)  # the PR's own failing checks
checks.machinery(check_node)  # "mergify" / "pr-autoupdate" / ""
checks.rows(head_commit)  # [CheckRow(name, state, machinery)] or None
```

## The watch

```python
from pr_events import engine, gh

watch = engine.Watch(
    ["owner/a", "owner/b"],
    gh.graphql,  # or your own retried reader: (query, **vars) -> (data, why)
    lambda slug: slug == "owner/a",  # a merge queue updates this repository's branches
    flag_labels=["queued"],  # labels named in an event's detail
)
for event in watch.tick():  # once per interval
    print(event)  # RED owner/b#12 @1a2b3c4d BLOCKED fail=unit
```

`query.pr_query()` is the read: open PRs (number, draft, mergeable, merge state, labels) and the
head commit's checks with the app and workflow that posted each, plus one probe per updater workflow
file (present on the default branch = something updates PR branches). No bodies, comments or files:
it is cheap enough to run every 90 seconds.

The read is paged: `query.PR_PAGE` (50) open PRs per page, because 100 PRs x 100 checks drew HTTP 502
from GitHub on a busy repository. `Watch` follows the cursor up to `max_pages` (10) pages; one failed
page fails the whole read (never half a list), and a list still unfinished after the last page is a
truncated read, `BLIND`. A head with more than 100 checks is an unreadable check list, never green.

A reader answers `(data, "")` or `(None, why)`. `gh.graphql` counts a PARTIAL answer (GraphQL's
`data` beside `errors`) as a failed read: the field an error nulled, a PR's check rollup, would
otherwise read as "no checks" and never as red.

## The command

```
pr-events --repos owner/a,owner/b [--interval 90] [--once] [--page 50]
          [--queue-repos owner/a] [--updater pr-autoupdate.yml ...] [--flag-label queued ...]
```

One stdout line per event; a character the console cannot encode is escaped, so no check name stops
the watch. `--queue-repos` must name repositories `--repos` reads (compared without case): a typo is
a usage error, never a silently noisier watch.

Exit 0 after an interrupt, or after a `--once` pass that read every repository in full. Exit 2 on a
usage error, a crash, or a `--once` pass that left a repository `BLIND` (it did not finish looking).
A crash first prints `BLIND pr-events crashed: <type>: <words>` on stdout, where the reader of the
watch is looking: a crashed watcher never goes quiet.

The standard library only. Reads go through the `gh` CLI (`gh api graphql`, bounded by a timeout,
never retried here), or through any reader you inject.
