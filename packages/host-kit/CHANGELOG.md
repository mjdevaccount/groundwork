# Changelog: host-kit

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Releases are tagged
`host-kit-vX.Y.Z`.

## [Unreleased]

## [0.3.0]

### Changed

- `textfile.py` (platform-kit 0.42.0's `textfile`, byte for byte): `textfile.write` reads the other `*.prom` files in its directory before it writes, and refuses
  (ValueError, nothing written) a family whose HELP or TYPE disagrees with another file's, or a
  series another file already carries. node_exporter merges a family across every file in the
  directory, and one such disagreement ("inconsistent metric help text") sets
  `node_textfile_scrape_error` for ALL of them: a writer whose new version renames its file and
  leaves the old one behind broke the scrape that way. A missing HELP counts as its own value (the
  collector's default help then disagrees with the other file's). `check=False` still opts out.
- Fails closed: a directory that cannot be listed, or a sibling `*.prom` that cannot be read, is an
  `OSError` from `write` and a new `put` rc 2 (could not look, nothing proven), never a silent pass.
  `put`'s family-clash scan used to skip an unreadable neighbour (only a file removed mid-scan is
  skipped now).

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
