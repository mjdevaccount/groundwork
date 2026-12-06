# Changelog: pr-events

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Releases are tagged
`pr-events-vX.Y.Z`.

## [Unreleased]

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
