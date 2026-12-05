# Changelog: serve-profiles

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Releases are tagged
`serve-profiles-vX.Y.Z`. A change to a bundled profile, or to what a render writes, is a change to
the committed golden files under `tests/serve_profiles_tests/golden/`, made on purpose.

## [Unreleased]

## [0.1.0]

### Added

- `serve_profiles.schema`: the profile manifest (TOML) as frozen pydantic models: hardware class,
  pins (llama.cpp stable tag, the b-build it ships, CUDA minor, an optional deliberately skipped
  tag, llama-swap, driver), models (Hugging Face repository, file, revision, sha256, quantization, role,
  residency, flags), `known_bad` rows and `evidence` rows with the tuple each was measured on.
  `GPU_ONLY_FLAGS` names the flags a CPU run drops; the renderer-owned flags are refused.
- `serve_profiles.rules`: the offline rules (a pin or flag the profile itself lists as known bad,
  a skip with no reason, a stale skip) and the pin check against upstream (the stable tag is not a
  prerelease, ships exactly the pinned b-build, and that build publishes the CUDA archive and its
  runtime), plus the proof verdict: `unproven` until an evidence row matches the pinned tuple.
- `serve_profiles.render`: a llama-swap `config.yaml` and a llama.cpp router presets INI
  (`llama-server --models-preset`), host values as inputs (paths, port, and the aliases one host's
  clients use).
- `serve_profiles.smoke`: fetch the pinned CPU build and a small public model (both sha256-verified,
  cached), boot `llama-server` with the profile's flags minus the GPU-only ones, and require one
  completion (with drafted tokens when the flags ask for drafting); `llama-swap -validate` at the
  pinned version.
- `serve_profiles.router`: the pinned build started as a router on a rendered presets INI, which
  must list every profile model with its aliases.
- `serve-profiles validate | check | render | smoke | swap-validate | presets-validate | list`:
  exit 0 clean, 1 findings, 2 could not look.
- The first profile, `16gb-blackwell`.
