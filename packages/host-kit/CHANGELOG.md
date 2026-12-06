# Changelog: host-kit

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Releases are tagged
`host-kit-vX.Y.Z`.

## [Unreleased]

## [0.3.1]

### Fixed

- `textfile.py` (platform-kit 0.42.1's `textfile`, byte for byte): `malformed` refuses a HELP line whose backslash is not `\\`, `\n` or `\"` (a trailing one
  included). expfmt reads any other escape as "invalid escape sequence" and the collector drops
  the whole file, so `write` wrote text node_exporter never served.

## [0.3.0]

### Changed

- `textfile.py` (platform-kit 0.42.0's `textfile`, byte for byte): `textfile.write` reads the other `*.prom` files in its directory before it writes, and refuses
  (ValueError, nothing written) text the collector's merge would drop: a family whose HELP or TYPE
  disagrees with another file's, a series another file already carries, or a name a
  summary/histogram's `_sum`/`_count`/`_bucket` claims across files. Two explicit HELP texts that
  differ set `node_textfile_scrape_error` ("inconsistent metric help text"); the rest are dropped at
  gather with only a log line, so nothing else would say so. A writer whose new version renamed its
  file and left the old one behind broke a scrape this way. The rules follow expfmt: a missing HELP
  is its own value, an empty one is none, HELP keeps trailing blanks and is unescaped; only a
  summary/histogram folds its suffixes (`_total` never folds); a family with no samples merges
  nothing. Every sibling is compared, even one `malformed` rejects (the collector still merges an
  uppercase TYPE or a duplicate series). `check=False` still opts out.
- `write(..., peers=[globs])`: a family split across files (one per instance) whose HELP or TYPE
  changes names its peer files, which may then lag the change. Without it every writer is refused
  against the others' old text and none can move first. Series and suffix claims still count; a
  bare string is a TypeError (it would iterate as characters, and `*` matches every file).
- Fails closed: a directory that cannot be listed, or a sibling `*.prom` that cannot be read
  (a dangling symlink included), is an `OSError` from `write` and a new `put` rc 2 (could not look,
  nothing proven), never a silent pass. `put`'s family-clash scan used to skip an unreadable
  neighbour. Only a file removed mid-scan is skipped.

## [0.2.0]

### Added

- `textfile.py`: the node_exporter textfile writer and strict checker (atomic, 0644, LF only,
  `malformed` refuses a file the collector would drop whole, `put` proves it served), vendored for a
  host's system `python3`. It is platform-kit's `textfile` module byte for byte, held so by the
  workspace test `tests/test_host_kit_twins.py`; it declares no tokens.

## [0.1.0]

### Added

- `host-kit vendor --write | --check` and `host_kit.vendor`: kit files rendered into a consumer's
  tree with its own token values (`host-kit.toml`) and held byte-equal at the pinned version. A
  running kit that is not the pin, or a config that cannot be read, is exit 2, never clean.
- `lib-env.sh` and `lib_env.py`: one .env reader per language that answers exactly what docker
  compose (compose-go v2.16.2) resolves, or refuses (exit 2) without printing a value. Their test
  re-asks docker compose itself where it is installed (CI).
