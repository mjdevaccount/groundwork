# Changelog: pr-events

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Releases are tagged
`pr-events-vX.Y.Z`.

## [Unreleased]

## [0.3.0]

### Added

- `Stale.urgent`: verdicts STALE says at FIRST sight instead of after `Stale.after` -- the ones only
  a person clears (a held bot update, a green PR nothing will land). Once per (PR, verdict), again
  after `restate`; a PR whose verdict turns ordinary is dropped until it sits. `--urgent VERDICT`.
- `Watch.board()` and `engine.Row`: every open PR the last read saw, one row each -- verdict, age,
  time since it last moved (the STALE clock, seeded from the answer's own dates: no stored state)
  and the head's check rollup. Drafts are DRAFT, a merge queue's batch PRs BATCH. `--board` reads
  once, prints the board (and any BLIND), and exits.
- `stale.ts`: the timestamp parser, public for callers dating a node the same way.

## [0.2.0]

### Added

- `query.search_query`: one read for every pull request a GitHub search matches (`is:open is:pr
  user:<owner>`), across repositories, each PR naming its repository and carrying the updater
  probes. `Watch(search=...)` reads it once per tick instead of once per repository: no repository
  list to forget. A failed or truncated search is `BLIND search`; a repository whose last PR closed
  says `GONE`.
- `STALE` events and `pr_events.stale`: a ready PR still for `Stale.after` (60 min) is said with the
  verdict of why it sits (`stale.summary`, or the caller's `Stale.verdict`), once per (PR, verdict)
  per still streak and again after `Stale.restate` (4h). A bot's own re-pushes are not progress
  (`Stale.bots`); a PR a moving merge queue carries is not stale (`Stale.batch_heads`). A PR seen for
  the first time is dated from the answer. `Watch(stale=None)` turns it off.
- Both reads ask for `rateLimit`; `Watch.reads`, `Watch.rate` and `Watch.usage()` say what they
  cost. The command prints the usage on stderr after the first pass and hourly.
- `PR_FIELDS`: both reads carry `title`, `headRefName`, `createdAt`, `author`, `autoMergeRequest`
  and the head's `committedDate`; `extra=` adds scalar fields (`body`).
- The command: `--search`, `--stale-after`, `--restate`, `--bot`, `--no-stale`; `--repos` is no
  longer required (exactly one of `--repos` and `--search`).

### Changed

- `gh.graphql` accepts an answer naming a `search` as well as a `repository`.

## [0.1.0]

### Added

- `checks`: a head's check rows (`rows`, `None` when the list is absent or truncated), the PR's own
  failing checks (`failing_names`), and the queue machinery classifier (`machinery`, `Machinery`):
  Mergify by app, an auto-update workflow by file name, by name only when no app is known.
- `query`: the lean open-PR GraphQL read (`pr_query`) with one probe per updater workflow file, the
  check-node fragment (`CHECK_FRAGMENT`) and the `Reader` contract.
- `engine`: `events` (RED, CONFLICT, BEHIND for one PR) and `Watch` (each event once per PR, head
  SHA and kind; GONE when a PR leaves the open list; BLIND once per failing or truncated streak, its
  PRs carried from the last full read). The reader and the "something updates this repository's
  branches" predicate are injected.
  The read is paged (`query.PR_PAGE` = 50, `engine.MAX_PAGES` = 10 pages): one failed page fails the
  read, a list unfinished after the last page is a truncated read. The memory is one entry per open
  PR. `Machinery` is hashable.
- `gh`: the `gh api graphql` reader, bounded by a timeout, raw-string variables, gh's own words. A
  partial answer (`data` beside `errors`) or a nonzero exit is a failed read.
- `pr-events` command (`--repos`, `--interval`, `--once`, `--queue-repos`, `--updater`,
  `--flag-label`, `--page`); a crash prints `BLIND pr-events crashed: ...` and exits 2, as does a
  `--once` pass that left a repository BLIND or a `--queue-repos` slug `--repos` does not name.
  Output escapes what the console cannot encode.
