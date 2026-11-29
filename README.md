# groundwork

Typed, dependency-light Python libraries, one package per concern. Each package under
`packages/` has its own version, changelog and release tag, so a fix to one package moves only
the consumers that pin it.

| package | what it holds | depends on |
|---|---|---|
| [`primitives-kit`](packages/primitives-kit) | shared contracts with no behaviour: the rate-budget protocol, its error tree, the vendor quota reading | pydantic |
| [`pack-contracts`](packages/pack-contracts) | what a pack is written against: a pack manifest read without importing the pack, the pluggy hookspecs and markers, a ledger that holds the versioning rule | pydantic, pluggy |
| [`platform-kit`](packages/platform-kit) | the service platform: typed config, one push path, a watchdog plane, a duplicate-guarded registry, a strict plugin loader, a FastAPI composition root, fingerprints, a Postgres rate budget, declared ingest lanes with a freshness verdict, shipped Windmill step templates, a push-quota policy reader with its CLI | stdlib core; per-extra: sqlalchemy + primitives-kit, pydantic-settings, fastapi + structlog, pluggy, dlt + structlog, pyyaml |
| [`market-ports`](packages/market-ports) | typed market-data ports: frozen rows, a three-step fetcher, capability-mapped providers, fallback chains that name the answering tier, retries, rate budgets, a plugin registry, a recorded-payload contract kit, and public-vendor adapters | pydantic, httpx, stamina, pyrate-limiter, pluggy, primitives-kit; per-extra: hishel, websockets, yfinance, openpyxl |
| [`content-data`](packages/content-data) | a content-source registry as data: `content.yaml` validated against plugin-registered kinds, prompt-pack pins with one fingerprint, a conformance kit, a Gmail source, embed-result helpers, a SQL repository base | pydantic, pyyaml, platform-kit[plugins], llm-ports; per-extra: sqlalchemy, dlt + the Google client, pydantic-evals + pydantic-ai |
| [`honesty-stats`](packages/honesty-stats) | statistics that keep an evaluation honest: deflated and probabilistic Sharpe ratios, the probability of overfitting (CSCV), purged and embargoed cross-validation, split-conformal intervals, proper forecast scores, false-discovery control, effective counts under overlap and serial dependence, cluster-bootstrap AUC, SPA / StepM / the Model Confidence Set, labeller agreement | numpy, scipy; `[arch]`: arch |
| [`learn-kit`](packages/learn-kit) | the fit side: one gate, one run ledger and one loop runner for learning loops, labelled-example readers, probability calibrators (Platt, isotonic, Venn-Abers), a verbal-confidence map and forecast combiners, walk-forward tuning | honesty-stats; per-extra: scikit-learn, venn-abers, river, optuna |

## Layers

Imports point down only. `primitives-kit` is the floor: it imports no other package in this
repository, so any library can depend on it without a cycle. `platform-kit` sits on it (its rate
budget raises primitives-kit's budget errors) and imports no other package here. `pack-contracts`
sits on the floor too and imports nothing that runs a pack: a pack depends on it alone, never on
platform-kit's loader. `market-ports` sits on the floor alone (its budgets speak primitives-kit's
contract) and imports no other package here. `content-data` sits on `platform-kit` alone (its
plugin loader, registry and lane core). `honesty-stats` is a floor of its own: numpy and scipy,
no package here at all, so a fitting library above it may import it. `learn-kit` is that
fitting library: it sits on `honesty-stats` alone and fits what honesty-stats scores, and
every fitting library it wraps is an extra. The rule is an import-linter
contract (`pyproject.toml`), run in CI. No
package names a consumer (`tests/test_no_consumer_knowledge.py` scans every one).

## Using a package

Pin the package's release tag and its subdirectory. The tag is `<package>-vX.Y.Z`:

```toml
[tool.uv.sources]
primitives-kit = { git = "https://github.com/mjdevaccount/groundwork", tag = "primitives-kit-v0.1.0", subdirectory = "packages/primitives-kit" }
```

### Consuming several packages

uv builds a package from this repository as a member of its workspace, so it resolves that
package's siblings from the SAME commit, whatever tag their direct references name. uv refuses
any other source for a workspace member. Pinning platform-kit at `platform-kit-v0.2.1` and
pack-contracts at `pack-contracts-v0.1.0` is therefore two URLs for one package, and uv fails with
"conflicting URLs". Pin every package you name directly at ONE tag: the release tag of the
package that names the others (here platform-kit, which names pack-contracts). That tag holds the
sibling code its release was checked against. A tag of a package that names none of the others
(say `pack-contracts-v0.1.0`) can hold an older platform-kit, and a later commit of a sibling can
hold unreleased code. If you need a sibling newer than the one that package names, there is no
consistent set until that package is released naming it:

```toml
[tool.uv.sources]
platform-kit = { git = "https://github.com/mjdevaccount/groundwork", tag = "platform-kit-v0.2.1", subdirectory = "packages/platform-kit" }
pack-contracts = { git = "https://github.com/mjdevaccount/groundwork", tag = "platform-kit-v0.2.1", subdirectory = "packages/pack-contracts" }
```

A dependency of yours that names a sibling at its own tag, such as a pack built against
`pack-contracts-v0.1.0`, is the same conflict. Resolve it once with
`[tool.uv] override-dependencies` naming that URL.

pip installs the tag each direct reference names, and uv installs the member's commit. They hold
the same code because every release is checked: at each `<package>-vX.Y.Z` tag, every sibling the
package names, and every sibling those tags name in turn, must have the same `src/` and
`pyproject.toml` as at its named tag (`tests/test_internal_deps.py`). The check runs on every PR,
with HEAD standing in for each package whose new version has no tag yet, so a release that would
split fails before its tag exists; the release workflow runs it again before it builds.

## Developing

```bash
uv sync --all-groups
uv run pytest -q --cov
uv run ruff check . && uv run ruff format --check . && uv run lint-imports
uv run mypy && uv run pyright --verifytypes primitives_kit --ignoreexternal
uv run pyright --verifytypes platform_kit --ignoreexternal
uv run pyright --verifytypes pack_contracts --ignoreexternal
uv run pyright --verifytypes market_ports --ignoreexternal
uv run pyright --verifytypes honesty_stats --ignoreexternal
uv run pyright --verifytypes learn_kit --ignoreexternal
uv run vulture
```

The coverage floor (`fail_under`) holds every package but market-ports, which keeps its own floor
until it reaches the workspace's (CI's `pytest` job reports the two apart), so a local
`uv run pytest --cov` over the whole workspace reports below 100 by that package alone.

platform-kit's SQL stores and rate budget run against a real Postgres: set
`PLATFORM_KIT_TEST_PG=postgresql://user:pw@host:port/db`, or leave it unset and a throwaway
`postgres:18` testcontainer is started (Docker needed; without Docker those tests skip locally).
CI's `pytest` job runs them against a Postgres service with `PLATFORM_KIT_TEST_PG_REQUIRED=1`, so
they cannot skip there; the `test-lowest` leg has no database and does skip them.

Releasing a package: bump its `version`, move `Unreleased` in its `CHANGELOG.md`, merge, then push
the tag `<package>-vX.Y.Z`. `release.yml` re-runs the gate, checks the tag against the package's
version, and attaches that package's sdist and wheel to a GitHub release.
