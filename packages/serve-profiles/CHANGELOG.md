# Changelog: serve-profiles

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Releases are tagged
`serve-profiles-vX.Y.Z`. A change to a bundled profile, or to what a render writes, is a change to
the committed golden files under `tests/serve_profiles_tests/golden/`, made on purpose.

## [Unreleased]

## [0.1.2]

### Changed

- `16gb-blackwell` pins llama-swap v280 (was v278). v280 sends `choices[].index` on its loading-state
  stream chunks, whose absence crashed LiteLLM and cut the stream (mostlygeek/llama-swap#1417), and
  prefers evicting idle models over busy ones. Nothing else in the tuple or the flags moves, and the
  render is still UNPROVEN: no evidence row was measured on the new tuple.

### Fixed

- The CLI no longer crashes when it prints text the console cannot encode. On a cp1252 console
  (Windows) a `smoke` reply holding a character outside the code page raised
  `UnicodeEncodeError` after the smoke had passed, so the run exited 1 on its output alone.
  stdout and stderr now escape such characters (`backslashreplace`).

## [0.1.1]

### Changed

- `16gb-blackwell` pins llama.cpp v1.1.1 (b12977) and llama-swap v278, the tuple a host running
  the profile already pins. v1.1.0 is passed, not skipped, so `llama_cpp_skip` is gone (a skip at
  or below the release is stale); the `llama-cpp-v1.1.0-mtp` known-bad row stays and names the
  upstream fix (ggml-org/llama.cpp#33384, in v1.1.1). CUDA 13.5 and every flag are unchanged, and
  the render is still UNPROVEN: no evidence row was measured on the new tuple.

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
