# Changelog: pack-contracts

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Releases are tagged
`pack-contracts-vX.Y.Z`. The contract version (`CONTRACT_VERSION`) is separate from the package
version; each release notes the contract it ships.

## [Unreleased]

## [0.2.1]

Contract 1.1, unchanged (the ledger's entries are byte-identical: neither `Contribution` nor
`PackSpec` inherits a member or declares a class/static method).

### Fixed

- `surface.protocol_surface` read only the protocol's own `vars`: a member a BASE protocol declares,
  and every `classmethod` / `staticmethod` (a descriptor, not `callable`), were missing, so a
  further contract (content-data's) could change either without its ledger seeing it. It now walks
  the MRO (the nearest definition wins; `object`, `Protocol`, `Generic` are machinery) and records
  a class or static method by its signature under that name.

## [0.2.0]

Contract 1.1 (a minor: everything a 1.0 pack declares loads unchanged).

### Added

- `PackManifest.contracts`, an OPTIONAL map of further contracts the pack is written against
  (contract id -> `MAJOR.MINOR`), and `contract_pins` (parsed). It is frozen and serialised by its
  type, not by a model validator, so the manifest's rules are unchanged; the ledger's 1.1 entry
  records the new optional property and nothing else.
- The reader checks each pin (stage `contract`, before validation, like `contract`):
  `parse_manifest` / `read_manifest` / `read_manifests` take `contracts=` (id -> `ContractVersion`,
  the contracts the host speaks). A pin the host does not satisfy, or an id it does not speak,
  refuses the pack by name. The READER (not the model) also refuses a non-empty map from a pack
  that targets `contract` 1.0: `PackManifest` alone accepts it. The default is
  `NO_CONTRACTS` (fail closed); `None` skips the pin check (a tool with no host).
- `python -m pack_contracts validate --speaks ID=MAJOR.MINOR`; `parse_spoken()` parses the flag
  (the id must be a slug; an id named twice is a usage error).

### Known gaps

- Which pins a loaded pack satisfied is not yet in any telemetry series (`Manifests.series()`
  labels are unchanged); a host that needs it reads `PackManifest.contract_pins`.
- `surface` holds ANY contract's ledger to the rule: `load_ledger(package, resource)` and
  `verify_ledger(..., evolve=, regenerate=)` (defaults unchanged), so a library's further contract
  reuses the rule instead of copying it.

### Changed

- `CONTRACT_VERSION` is 1.1; `surface-ledger.json` gains the 1.1 entry.
- README: the C2 seam section names the loader that plugs in, `platform_kit.packs` (docs only).

## [0.1.0]

Contract 1.0.

### Added

- `PackManifest` (pydantic v2, `extra="forbid"`, frozen): `id`, `version`, `contract`, `tier`,
  `provides`, `needs`, `title`, `description`; `Tier` (`declared` < `loads` < `conformant`).
- `read_manifests()` / `read_manifest()`: every `pack_contracts.manifest` entry point, sorted, read
  and validated without importing the pack; every failure a `ManifestError(pack, stage)`;
  `Manifests.series()` for the host's exporter.
- The pluggy surface: `PROJECT_NAME`, `PLUGIN_GROUP`, the `hookspec` / `hookimpl` markers,
  `PackSpec.register_contributions`, the `Contribution` protocol and `contribution_key`.
- The versioning rule (a minor adds only hooks, defaulted parameters, protocols and optional
  manifest properties; everything already there stays unchanged) and `surface-ledger.json`, the
  append-only ledger of the whole surface (names, hook parameters with annotations and defaults,
  protocol members, the manifest schema). `verify_ledger()` holds it to the rule;
  `append_only_errors()` holds every released copy (git tags and `base`) to be a prefix of it.
- `PackManifest` and `ManifestRecord` hash by value. A JSON manifest that repeats a key is refused
  at `read`; the `contract` stage is checked before `validate`.
- `pack-manifest.schema.json`, the committed JSON Schema projection of `PackManifest`.
- `python -m pack_contracts schema | surface | validate FILE...`.
