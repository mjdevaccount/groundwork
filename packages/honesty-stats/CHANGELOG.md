# Changelog: honesty-stats

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Releases are tagged
`honesty-stats-vX.Y.Z`.

## [Unreleased]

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
