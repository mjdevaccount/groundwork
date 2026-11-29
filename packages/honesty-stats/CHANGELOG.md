# Changelog: honesty-stats

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Releases are tagged
`honesty-stats-vX.Y.Z`.

## [Unreleased]

## [0.2.0]

### Added

- `sample_weighting`: average uniqueness of overlapping labels (Lopez de Prado, AFML ch. 4), the
  effective count, labels sharing one horizon, per-group uniqueness weights, and the weighted rate
  and Brier score.
- `coverage`: a fail-closed classifier of a sampled window (`complete`, `sparse`, `truncated`,
  `overrun`, `unknown`), its thresholds as keyword arguments.
- `cluster_auc`: the Mann-Whitney AUC, stratified on request, with a cluster-bootstrap interval that
  is withheld below `min_clusters` or when most draws are one-class.
- `trials`: Galwey's effective number of independent trials (`numpy.corrcoef`, `numpy.linalg.eigvalsh`).
- `rank`: Spearman (and weighted) rank correlation, its t statistic, the Student-t p-value, the
  minimum track-record length in correlation units, the expected maximum over N trials, and
  Fisher's r-to-z difference test.
- `dependence`: Bartlett effective counts for a correlation and for a mean, the Politis-White
  stationary-bootstrap block length, and (`[arch]`) stationary-bootstrap mean intervals.
- `multitest`: `qvalues` (scipy's `false_discovery_control`, an untested hypothesis kept as None) and
  `expected_max_z`, which `sharpe.sr0_from_variance` now uses. `expected_max_z` takes a FRACTIONAL
  count as it is (`trials.effective_trials` returns one; flooring it would under-correct) and floors
  the result at 0.0: identical for whole counts, and `sr0_from_variance` no longer goes negative for
  a count just above 1.
- `snooping` (`[arch]`): Hansen's SPA, Romano-Wolf StepM and a Model Confidence Set summary, the
  differentials studentized once before arch sees them.
- `mcs` (`[arch]`): the Hansen-Lunde-Nason Model Confidence Set (range statistic) by block, with
  duplicate columns collapsed, the integer `arch_block_size`, and a sentinel `power_check`.
- The `[arch]` extra (`arch>=9.0`), imported inside the functions that need it only.

### Changed

- `import honesty_stats` loads no submodule: each loads on first attribute access (PEP 562), so the
  package import costs neither scipy nor arch. `from honesty_stats import basic` and
  `honesty_stats.basic` work as before. The new modules import scipy when called.

The modules arrive from one earlier home with a numerical parity test that holds them to it
(`test_parity_promoted.py`, frozen in `parity_promoted_frozen.json`): every number agrees, all but
`trials` bit for bit (`numpy.corrcoef` replaced a hand-written correlation; the counts agree to the
fixture's tolerance). Renamed or reworded on the way:

- `coverage.classify` takes `window_open` / `window_close`; its reasons say "samples" where the
  earlier version said "snapshots".
- `spa_test`'s result names its winner `best_model` (was `best_config`); the procedures' `note`s and
  the MCS's underpowered reason name models and rows.
- `spans_from_timestamps` and `effective_n_from_timestamps` take `horizon` (was `horizon_min`): the
  timeline's unit is the caller's.

Fail-closed where the earlier version was not (no parity case reaches these; each has its own test):

- A non-finite input is unknown, never full credit: `dependence`'s effective counts and
  `optimal_block_length` return NaN (the earlier version returned the raw count, or a block of 1),
  the stationary-bootstrap intervals return None, `rank.corr_tstat`, `fisher_z_test` and
  `expected_max_corr` return None, and `cluster_bootstrap_auc` withholds the AUC and its interval
  (one NaN score used to leave a finite `p_le_half`).
- `expected_max_z`, `expected_max_corr` and `sharpe.expected_max_sharpe` / `deflated_sharpe` /
  `sr0_from_variance` no longer floor a fractional trial count (`n_trials` is typed `float`): an
  effective 1.9 trials used to apply no deflation at all. A NaN count gives NaN, an infinite one an
  infinite bar.
- `spa_test` and `stepm` read a negative `benchmark_idx` from the end; it used to keep the benchmark
  among the models it was compared with.

## [0.1.1]

### Fixed

- `typing.get_type_hints` raised `NameError` on `forecast.walk.Event`: its `Mapping` and `datetime`
  annotations were imported only under `TYPE_CHECKING`. Both are runtime imports again; no number
  this package returns changes.

## [0.1.0]

### Added

- `sharpe`: the Probabilistic and Deflated Sharpe Ratios, the expected maximum Sharpe ratio of N
  null trials, the Mertens / Lo standard error, the minimum track-record length, and
  `gate_candidate`, one candidate's deflation check.
- `pbo`: the probability of overfitting a selection by CSCV, with the degradation slope, the
  probability of loss and the modal-winner share that says when the slope can be read.
- `purged_cv`: purged and embargoed combinatorial cross-validation folds, with the path count
  (`num_paths`) kept apart from the split count (`num_splits`).
- `conformal`: Mondrian split-conformal intervals with held-out coverage, and binary label sets
  that abstain rather than claim confidence they cannot back.
- `multitest`: `bh_fdr`, Benjamini-Yekutieli / Benjamini-Hochberg false-discovery control.
- `agreement`: Cohen's kappa and its interval, Gwet's AC1.
- `forecast`: proper scores of binary forecasts (`score`), skill over a per-event reference with a
  cluster-bootstrap interval (`skill`), and a time-ordered combiner replay (`walk`).
- `basic`: the Wilson interval, the (weighted) Brier score on numpy, a Student-t mean interval,
  the sample mean and sd, the Sharpe ratio and an OLS slope.

The modules arrive from two earlier homes, with numerical parity tests that hold them to those
implementations. Every value those tests feed is unchanged; four edge inputs changed on the way:

- `conformal.bucketed_report` reads every row's group label one way, so a falsy label (`0`, `""`)
  is its own group in the live interval and the held-out coverage, as it already was in the
  calibration residuals; before, those two read it as `"unknown"`.
- `basic.brier` raises `ValueError` on an outcome other than 0 or 1; the earlier version
  binarized it silently (`y=[2, 2]` scored as if it were `[1, 1]`).
- `basic.brier` raises `ValueError` on a NaN or infinite weight, as the scikit-learn call it
  replaces did, instead of returning NaN.
- `sharpe.min_trl_psr` returns None where the variance bracket is not positive (where
  `sharpe_se` is None), instead of a track-record length below 1.
