# CLAUDE.md

Operating rules for this workspace. The tour is `README.md`; history is each package's
`CHANGELOG.md`.

## Rules

- **One package per concern**, under `packages/<name>/` with its own `pyproject.toml`, `src/`,
  `tests/`, `README.md` and `CHANGELOG.md`. A package is released alone, by the tag
  `<name>-vX.Y.Z`; the tag must equal that package's `version` (`release.yml` refuses otherwise).
- **Imports point down only.** The layers are import-linter contracts in the root
  `pyproject.toml`; a new package joins them in the change that adds it. `primitives-kit` is the
  floor and imports no other first-party package.
- **primitives-kit is pure**: the standard library and pydantic, nothing else (the workspace's
  `tests/test_floor_purity.py` reads the source and the installed metadata). It holds contracts
  only: protocols, error trees, value types. A contract enters only when two libraries that cannot import
  each other each carried a copy and the copies had drifted; the change that adds it names both.
- **platform-kit's core is stdlib**: `registry`, `stamp`, `sqlkit`, `notify`, `watch`, `lanes`, `jobs` and
  `windmill` (except `notify.ledger`, `watch.state` and `jobs.queue`'s `store`, `journal`, `client`,
  `worker` and `background`, which are `[sql]`, `lanes.land` and
  `lanes.destination`, which are `[dlt]`, `notify.alertmanager`, which is `[alertmanager]`, and
  `windmill.tree`, which is `[windmill]`)
  import the standard library only; every
  other module imports only its extra's declared dependencies, and no core module imports an
  extra's module
  (`packages/platform-kit/tests/test_purity.py`, which also reads the installed metadata). A new
  extra module joins `MODULE_EXTRA` there; a core module reaching an extra's module inside a
  function only (the notify CLI's `am-night`) is a declared `LAZY_EXTRA_EDGES` entry.
- **pack-contracts is what a pack depends on**: the standard library, pydantic and pluggy
  (`packages/pack-contracts/tests/test_pack_purity.py`), never platform-kit. A hookspec or
  manifest change is entered in `surface-ledger.json` as a new contract version, and a minor only
  adds (`pack_contracts.contract`).
- **honesty-stats SCORES, it never fits**: the standard library, numpy and scipy, and no other
  first-party package (the workspace's `tests/test_floor_purity.py`, the
  `stats-floor` import contract). Its one extra, `[arch]`, is imported INSIDE functions only
  (the same test refuses a module-level import), and `import honesty_stats` loads no submodule
  (`test_import_cost.py`). A function that fits a model belongs in a fitting package above
  it. A change to a number it returns is a change to a frozen parity fixture
  (`parity_frozen.json`, `parity_promoted_frozen.json`), made on purpose and named in the CHANGELOG.
- **learn-kit FITS, over honesty-stats**: its core is the standard library and honesty-stats
  (the `learn` and `learn-core-is-light` import contracts, `test_core_imports.py`); every fitting
  library is an adapter under its own extra, and no package below it imports it.
- **mcp-catalog stands ALONE**: PyYAML and jsonschema, no first-party package, and none imports it
  (the `mcp-catalog-alone` / `mcp-catalog-unimported` contracts; `mcp-catalog-layers` inside it).
  A check that cannot look exits 2, never 0; a change to a render is a change to the committed
  golden files under `examples/`, made on purpose.
- **host-kit stands ALONE and ships FILES**: the standard library only, no first-party package, and
  none imports it (`host-kit-alone` / `host-kit-unimported`). What it ships is `host_kit/files/`,
  VENDORED into a consumer by `host-kit vendor --write` and held byte-equal by `--check` at the
  consumer's pin (exit 0/1/2); a consumer's value enters only as a declared token (`vendor.TOKENS`).
  A shipped file that is ALSO a platform-kit module (`textfile.py`) is its byte twin
  (`tests/test_host_kit_twins.py`): edit both or neither. A change to a shipped file is a release every consumer re-vendors; its harness
  (`tests/host_kit_tests/lib-env.test.sh`) runs the readers against docker compose.
- **pr-events stands ALONE**: the standard library only, no first-party package, and none imports it
  (`pr-events-alone` / `pr-events-unimported`; `pr-events-layers` inside it). Queue machinery is
  never the PR's red, an unreadable or truncated read is never green or GONE, and each guard has a
  test that fails under the mutant removing it (`test_engine.py`).
- **No consumer knowledge** in any package: no application names, hostnames, addresses, schema
  names, symbol lists or a consumer's environment-variable names. Docstrings state the contract.
  `tests/test_no_consumer_knowledge.py` scans every package against one deny-list (sha256 digests,
  `ci/consumer-words.json`); CI's `pr-words` job holds a PR's commit messages, title and body to the
  same list (the squash commit carries the messages and the title, and public history is never
  rewritten). A package's `own_subject` grant is a path: it does not cover that text.
- **Unknown is `None`, never `0`.** Datetimes carry a timezone. Value types are frozen.
- **Typed surface**: `mypy --strict` and `pyright --verifytypes` at 100% per package.
- **Coverage floor** in the root `pyproject.toml` is raised, never lowered.
- Branch + PR into `base`, squash, auto-merge armed. CI's `test` job is the required check.
- **CI is proportional** (`ci/affected.py`): a PR runs the packages it changes plus their reverse
  dependents; root changes, pushes to `base` and the nightly run everything. A new package needs
  a leg in `ci/test-lowest.toml`. A test that needs a REAL server, binary or upstream is a contract:
  `@pytest.mark.contract("<id>")` plus its row in `ci/contracts.toml` (the adapter's paths and
  locked distributions); its package's fake runs the same suite on every change.
