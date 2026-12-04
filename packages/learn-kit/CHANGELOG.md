# Changelog: learn-kit

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Releases are tagged
`learn-kit-vX.Y.Z`.

## [Unreleased]

## [0.4.2]

### Fixed

- `loop.run` calls `fit` in a worker thread (`asyncio.to_thread`). The `Loop` protocol makes `fit`
  pure, and it is the CPU-heavy stage: run inline it held the caller's event loop for the whole fit
  (6.4s inside a web service). `evidence`, `clauses` and `apply` still run on the loop.

## [0.4.1]

### Fixed

- The missing-extra error now names the git source
  (`learn-kit[x] @ git+https://github.com/mjdevaccount/groundwork#subdirectory=packages/learn-kit`).
  It used to say only `learn-kit[x]`, which pip resolves on PyPI. learn-kit is not published
  there and the name is unclaimed, so anyone who registered it would have been installed instead.

## [0.4.0]

### Added

- `adapters.mlflow` (extra `[mlflow]`, not in `all`): `MlflowRunLedger` (one MLflow run per
  `RunLedger.append`; the whole row is JSON in the run's tags, so `latest` reads it back from the
  search result with no artifact store) and `MlflowModelRegistry` (a registered model per name, a
  model version per `register`, aliases as MLflow aliases), against a tracking server or a local
  `sqlite:///` store. Neither raises: MLflow refusing a value is a `request_fault`, anything else
  (a server down included) is `unavailable`. `NAMESPACE` (`learn_kit`) prefixes every tag, the
  backing run's artifact path and the default registry experiment; `namespace=` reads and writes a
  store under another prefix, and one that cannot prefix an MLflow tag key raises `ValueError`.
  The extra is `mlflow-skinny`, SQLAlchemy and Alembic (MLflow 3 opens a local store through
  them). MLflow's own tracking and registry are what it drives; the adapter adds only the mapping
  of the two ports onto them.

The adapter arrives from llm-ports 1.62.0 (`llm_ports.adapters.mlflow`), unchanged in behaviour but
for the fix under Fixed, with its suite: every check runs against a real `mlflow server` and a
SQLite store, including the run-ledger and model-registry contracts
(`tests/learn_kit_tests/_store_contract.py`, the same checks llm-ports' `testing.conformance` runs,
held against this package's own stores too). Its
tags read `learn_kit.*` here and `llm_ports.*` there; llm-ports' copy becomes a re-export of this
one with `namespace="llm_ports"`, so a store it wrote stays readable.

One test there never fired: its "another writer created the experiment first" case found the
experiment on the first look, so the race branch went unrun. It is rewritten here to miss once,
then read the other writer's experiment.

### Changed

- honesty-stats is required at 0.5.0 (was 0.3.0): the release this package's suite runs against in
  the workspace, so a pip install gets the same honesty-stats code as the tests (the workspace's
  `test_internal_deps.py` refuses a release naming an older tag).

### Fixed

- A `model` whose keys mix types (`{1: "a", "b": 2}`) is a `request_fault` from every registry.
  The refusal check serialised it unsorted, which passes, while `JsonlModelRegistry` and the MLflow
  registry write it with sorted keys, which raises: the JSON-lines registry raised `TypeError` from
  `register` (and `MemoryModelRegistry` stored what no other registry could). The registry
  contract checks this case now.

## [0.3.0]

### Added

- `hazard`: a discrete-time hazard from right-censored spells (`Spell`): `fit` (the pooled
  person-period hazard, each bucket's life-table rate Beta-ridged toward the pooled rate; `flat`
  below `min_n` spells or `min_events` events; a group's own curve only above `min_group_n` /
  `min_group_events`; returns `HazardFit`), and the readouts `curve`, `hazard`, `survival`,
  `first_crossing`, `bucket`. lifelines and statsmodels were checked: neither fits a ridged
  discrete-time curve with evidence floors per group. Every threshold is a parameter.
- `shrinkage`: `HierarchicalShrinkage` (unit -> group -> stratum empirical-Bayes rates and means,
  the estimator parameter protocol; `strata_`, `groups_`, `rate_`, `mean_`), `beta_binomial_strength`
  and `normal_pseudo_count` (the two method-of-moments prior strengths), `Cell`, `Pool`, `Prior`.
  scikit-learn's `covariance` estimators shrink covariance matrices, not rates or means, and scipy
  and statsmodels fit no hierarchical beta-binomial by moments, so it is written here, standard
  library only (no `[sklearn]` needed; `sklearn.base.clone` accepts it).
- `adapters.sksurv` (extra `[sksurv]`, in `all`): `concordance`, Harrell's C of a `hazard` fit on
  held-out spells, by `sksurv.metrics.concordance_index_censored`; fewer than two spells, no
  comparable pair or a non-finite input is None. lifelines' `utils.concordance_index` returns the
  same number (an out-of-tree seeded cross-run at the move, 3,000 cases with integer durations and so
  many tied times: no difference), but every lifelines release caps pandas below 3.

The additions arrive from a consumer's hazard model and its per-unit base rates. On the seeded
inputs of `tests/learn_kit_tests/_cases_030.py` this package returns the earlier implementations'
numbers (frozen in `parity_030_frozen.json`: every hazard curve at its 6 places, every concordance,
every shrunk rate and mean, strength and pseudo-count at relative 1e-9).

Departs from the earlier implementations on purpose:

- `hazard.fit` of no spells, or of a duration that is negative or not finite, is None. The earlier
  fit returned a flat curve at a rate of 0 for no spells (an unknown rate written as 0).
- `concordance` counts a spell censored at an event's time as comparable (Harrell's and lifelines'
  convention); the earlier count left that pair out, so its C differed wherever durations tie.
- `HierarchicalShrinkage` leaves a row whose outcome sum is None or not finite out of every mean,
  trials included (the pseudo-count's degrees of freedom too), and its own mean is None. The
  earlier fit summed the known outcomes over ALL trials, so an unmeasured row pulled every pooled
  mean toward 0 and shrank the within-unit variance.
- `HierarchicalShrinkage` leaves units with no trials out of the strength estimate whatever
  `min_n` is (with `min_n <= 0` the earlier estimate went through an infinite noise term to the
  ceiling), refuses strengths outside finite `0 <= strength_min <= strength_max` (a negative floor
  pushed rates outside [0, 1]), and returns None for a mean that overflows.
- `hazard.fit` refuses an `n_buckets` that is not a whole number >= 1 and a `t_max` that is not
  finite and > 0 (the earlier fit read 0 buckets as 1 and a non-positive edge as 1.0).
- `hazard.bucket` puts an infinite time in the last bucket and raises for NaN (the earlier index
  raised on both).
- `first_crossing` compares the hazards it is given at full precision; the earlier readout compared
  6-place values, so a consumer reading a stored, rounded curve gets the earlier answer only by
  storing and reading the rounded curve.
- `concordance` reads risks within 1e-8 as tied (scikit-survival's `tied_tol`); the earlier count
  tied exact equality only. It scores a finite negative duration, which `fit` refuses.

## [0.2.0]

### Added

- `gate.above` and `gate.below`: strict comparisons (AT the bar fails), for a bar such as "the
  interval's low end clears zero" or "the overfit probability is under 0.2".
- `weights`: `shrink` (empirical-Bayes shrinkage toward 0 by the effective sample size), `earn`
  (a trust gate, shrinkage, a clamp to `[-w_max, w_max]`, then smoothing of the SIGNED weight, so a
  sign reversal decays the old direction before it grows the new one; returns `Earned`) and `tilt`
  (the earned weights' vote on the current readings, clamped). Every threshold is the caller's.
- `lifecycle`: `DeathRules` and `envelope` (the rules a promoted candidate's forward record is held
  to, the drawdown envelope derived from its own replay with floors); `health` (one forward record
  read against them: `unmeasured`, `healthy`, `review`, `breach`, by a fixed precedence, on
  honesty-stats' `cusum_below`, `psr_persistence` and `drawdown`; returns `Health`); `retire` (a
  hard loss floor, then a Wald SPRT accepting "no edge", then truncation of a test still leaning
  null; returns `Retirement`); `pick_challengers` (free slots filled from a replay's winner and
  ranking only, so a forward record never feeds selection).
- `identity`: `fingerprint` (sha256 over the canonical identity fields: values casefolded and
  whitespace-collapsed, then compact sorted JSON; None when a required field is blank) and
  `normalize`. The canonical JSON is `platform_kit.stamp.fingerprint`'s, pinned equal by a
  workspace test (`tests/test_fingerprint_vectors.py`); the core still imports no platform-kit.

The additions arrive from a consumer's promotion gate, weight learning, lifecycle and paper-loop
rules and test registry. At the move, thin wrappers rebuilding the earlier shapes ran against the
earlier implementations on about 60,000 seeded cases with no difference; this package's outputs on
fixed inputs are frozen in `tests/learn_kit_tests/parity_020_frozen.json`.

### Changed

- `gate.at_least` and `gate.at_most` read the threshold like the value: a threshold that is None,
  NaN or infinite (a MEASURED bar that could not be measured, such as a required track-record
  length) leaves the clause unevaluated, so it never passes. A finite threshold reads as before.
- honesty-stats is required at 0.3.0 (`sequential`, `sharpe.psr_persistence`, `basic.drawdown`).

Departs from the earlier implementations on purpose:

- An infinite metric leaves a gate clause unevaluated. The earlier gate rejected only None and NaN,
  so an unbounded effective sample size or slope read as a pass.
- `lifecycle.health` compares its statistics unrounded. The earlier read compared 4-place values,
  so a CUSUM of 5.00004 did not breach `h = 5`.
- `lifecycle.health` and `lifecycle.retire` return `could_not_run` for a non-finite observation or
  an inconsistent count (more wins than comparisons); the earlier versions computed through them.
  A non-finite `expected` leaves only the CUSUM unmeasured, as a missing `sigma` does.
- `weights.shrink` returns None for an unknown value or sample size; the earlier version returned
  0.0 for a missing value and NaN for a NaN one.
- `weights.earn` with a NaN value or a non-finite sample size targets 0 and DECAYS. The earlier
  version's NaN target clamped to `+w_max`, so an unknown edge grew the weight toward the cap. A
  non-finite `prior` raises (it yielded a NaN weight).
- `weights.tilt` skips an input whose weight or direction is not finite. The earlier version's NaN
  sum clamped to `+cap`, the strongest possible vote, whatever the direction.
- `lifecycle.retire`'s reasons are generic ("comparisons"); a consumer with its own wording rebuilds
  them from `rule` and `sprt`. Bool counts raise TypeError, a non-finite `floor` ValueError.
- `identity.normalize` sorts a set's members (the earlier `str()` of a set follows the process's
  hash seed, so the same test could fingerprint differently per run).

## [0.1.0]

### Added

- The learning-loop core: `Example`, `Clause`, `Verdict`, `LedgerRow` and the store results;
  `gate` (clause helpers and `decide`); `loop` (`run`, `record`, `failed`); the `RunLedger`,
  `ExampleStore`, `WritableExampleStore`, `ModelRegistry` and `Loop` ports with in-memory and
  JSON-lines implementations (`stores`, `registry`); `examples` (`coverage`, `pairs`,
  `agreement`, `few_shot`).
- `forecast`: the `Forecast` / `Resolved` values, the `Calibrator` port, `PiecewiseLinear`,
  `PlattCalibrator`, `HedgeMap`, `LogitPool`, `PriorPool`, `BestVoice` and the scikit-learn
  `get_params` / `set_params` contract (`Params`).
- `adapters`, each behind its extra: `sklearn` (`IsotonicCalibrator`), `venn-abers`
  (`VennAbersCalibrator`), `river` (`RiverLogitPool`), `optuna` (walk-forward tuning of a
  combiner, a journal storage on SQLAlchemy) and `optuna-dashboard` (the study UI).

The modules arrive from llm-ports 1.35.0 (`llm_ports.learn` and the fit side of
`llm_ports.forecast`, with the four fitting adapters), unchanged in behaviour, with their suites.
What they scored with now comes from honesty-stats 0.1.0, the same code at numerical parity:
`combine.Combiner` is honesty-stats' `forecast.walk.Combiner`, the probability checks are its
`forecast.valid_p` / `finite_real`, the pools' Brier and clip are its `forecast.score`, and
`examples`' kappa and AC1 are its `agreement`. `llm_ports.learn.stats` (false-discovery control,
agreement) and the scoring half of `llm_ports.forecast` are honesty-stats', not this package's.
The MLflow ledger and registry adapter, and the conformance checks for the ledger and registry
ports, stay in llm-ports for now.

One difference a caller can see: importing the core loads numpy and scipy (honesty-stats' floor),
where the llm-ports modules were standard library only. No core module imports either directly,
and every public dataclass still resolves its annotations at runtime (`typing.get_type_hints`),
which a test holds.
