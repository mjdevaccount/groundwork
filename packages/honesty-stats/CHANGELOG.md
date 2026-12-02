# Changelog: honesty-stats

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Releases are tagged
`honesty-stats-vX.Y.Z`.

## [Unreleased]

## [0.5.0]

### Added

- `investing`: `AlphaInvesting`, a Foster-Stine (2008) alpha-investing wealth ledger for a session
  that may look at any number of slices. Each test invests `spend_frac * wealth` and runs at level
  `phi / (1 + phi)`; only a discovery the caller reports as gated earns `alpha` back, a bare look can
  only cost, and at or below `floor` the wealth is spent and `can_test()` is False. `alpha`,
  `spend_frac` and `floor` are required keywords (no default level is chosen for the caller); the
  spent note is a parameter. `state()` returns an `InvestingState`. `online-fdr` 1.0.0 was checked
  and does not fit: its alpha-investing decides each test from a p-value itself.
- `verdict`: `evidence_tier` (one answer is exactly one of `insufficient`, `no_edge`, `interesting`,
  `promotable`; `promotable` only through a gate that ran and promoted) and `family_verdict` (a
  searched family's winner is `supported`, `refuted` or `inconclusive`; an unknown mean or bound
  decides nothing).
- `rank.sign_rank_agreement`: the sign agreement and Spearman correlation of two estimates per item,
  over the items that carry both, returned raw (unrounded) as a `SignRankAgreement`; fewer than 2
  items is None and fewer than 3 leaves the correlation None.

The three arrive from one earlier home with a numerical parity test (`test_parity_050.py`, frozen in
`parity_050_frozen.json`): every wealth, level, tier, verdict, count and correlation agreed exactly.

## [0.4.0]

### Added

- `baseline`: a hit rate read against the rate luck earns on the SAME items, never against a fixed
  50%. `independence_excess` keeps a labeller's own side mix and the outcome mix per stratum and
  takes Cohen's expected agreement as the base; `placebo_excess` takes per-item real and placebo
  trial counts (the host builds the placebo pairings, Osler 2000's arbitrary-level design) and pools
  the placebo hit share by real trials. Both return an `Excess` (`n`, `clusters`, `hit`, `base`,
  `excess`, `lo`, `hi`) with a percentile interval that resamples whole clusters through
  `scipy.stats.bootstrap`; no items is None, and an undefined base or interval is None, never 0.

The module arrives from one earlier home with a numerical parity test (`test_parity_040.py`, frozen
in `parity_040_frozen.json`): every structure, count and None agreed exactly and every number bit
for bit. Added on the way: negative counts and hits above trials raise `ValueError`, and the
minimum cluster count for an interval is a parameter (`min_clusters`, default 5).

### Changed

- The scipy floor is 1.15 (was 1.11.2): the first release whose `stats.bootstrap` takes `rng`,
  which `baseline` seeds. The suite passes at the new floor (CI `lowest-direct`).

## [0.3.0]

### Added

- `sequential`: Wald's SPRT of a Bernoulli rate on win/loss counts (`sprt_llr`, `sprt`, with an
  optional minimum sample), the minimum detectable rate at a sample size (`mde_rate`), the latest
  pre-registered look reached (`look_reached`), and Page's one-sided CUSUM of a shortfall
  (`cusum_below`). statsmodels and scipy have no SPRT; the module is the standard library.
- `proportions`: `two_prop_lift` (the unpooled Wald lift of a pool over its control, with the
  one-sided p-value for a positive lift; a `Lift` value), `z_two_sided`, and `sentinel_bar`, a
  seeded bootstrap percentile of a known-null sentinel's mean lift. statsmodels'
  `confint_proportions_2indep(method="wald")` gives the same interval; it is not a dependency here.
- `separation`: `cohens_d`, `separate` (group sizes, means, rank AUC on `cluster_auc.auc`, Cohen's
  d, strength) and `rank_features`.
- `rank.walk_forward_ic`: per-fold rank correlation over contiguous, purged time folds, with the
  information ratio, sign consistency and the latest fold as a locked holdout (a `WalkForwardIC`).
  The minimum fold size and distinct-value count are parameters.
- `trials.mean_pairwise_rho` and `trials.effective_trials_from_rho`: Harvey and Liu's `N^(1 - rho)`
  effective trial count from the mean correlation of keyed outcome vectors on their overlaps.
- `sharpe.psr_persistence` (the current PSR(0) and how many trailing observations its
  expanding window sat below a floor) and `sharpe.min_trl_count` (MinTRL in whole observations,
  never below a stated floor).
- `basic.drawdown`: the deepest and current drawdown of a cumulative path and its time under water
  (a `Drawdown` value).

The additions arrive from one earlier home with a numerical parity test (`test_parity_030.py`,
frozen in `parity_030_frozen.json`): every decision, count and flag agrees exactly, and every
number to the precision the earlier version reported it at. This package does not round its
results; the earlier versions rounded most of them to 4 or 6 places. Renamed on the way: the SPRT's
decisions are `accept_h0` / `accept_h1` / `continue` (were `futile` / `earning` / `continue`), and
the lift's fields are `rate`, `lo`, `hi` (were `hit_rate`, `ci_lo`, `ci_hi`).

The earlier home's Benjamini-Yekutieli q-values ARE `multitest.qvalues` (equal on every family the
parity run fed), and its keyed Benjamini-Hochberg is `multitest.bh_fdr(..., dependent=False)`, so
neither is added a second time.

Departs from the earlier version on purpose (the parity run compared everything else):

- `sentinel_bar` takes each resample index from the generator's HIGH 32 bits. The earlier version
  used `state % n`, and the low k bits of a power-of-two LCG cycle with period 2^k: at a pool of
  2, 4, 8, ... lifts every resample drew each lift exactly once, every resample mean was the sample
  mean, and the bar sat ON the mean instead of above the sentinel's luck (too low at any even size).
  Its bars therefore differ from the earlier version's in general (not for a single lift, and not
  where a pool so small has few distinct resample means that the percentile lands on the same one).
- `mean_pairwise_rho` counts a pair it cannot correlate (too little overlap, a constant side, a
  non-finite outcome) as 0 in the mean. The earlier version averaged the measured pairs only, so 20
  trials with one identical pair and 189 unmeasured ones read as `rho_bar = 1` and ONE effective
  trial. Equal to it whenever every pair is measured.
- `min_trl_count` returns None where no length clears the bar (the earlier version returned its
  floor, the most permissive answer, for a losing series), and `psr_persistence` returns
  `(None, None)` for a series too short to read (was a run of 0).

Fail-closed where the earlier version was not (no parity case reaches these; each has its own test):

- A non-finite value is unknown, never a number: `cusum_below` returns None (a NaN observation
  used to reset the statistic to 0, reading as healthy), `separate` withholds its means, AUC and d,
  `sentinel_bar` returns None, `psr_persistence` returns `(None, 0)`, `drawdown` returns None, and
  `mean_pairwise_rho` skips the pair.
- `effective_trials_from_rho` charges the full count for a NaN correlation (the earlier version
  returned 1.0, the most flattering count there is), and refuses a fractional trial count with
  TypeError instead of flooring it. Every count in `sequential` and `proportions` refuses a float
  the same way.
- `two_prop_lift` returns None for a success count outside `[0, size]`, and raises for `alpha`
  outside (0, 1) (the earlier version accepted up to 2; `alpha = 1` gave a zero-width interval).
- `sentinel_bar` raises for `pctile` outside [0, 100] (the earlier version clamped the index) and
  for `boot < 1` (an IndexError there).
- `walk_forward_ic` raises for `embargo < 0` (the earlier version pulled the previous fold's last
  sessions into the next fold: a leak) and for `n_folds < 2` (one fold can never post a summary).
- `mean_pairwise_rho` reads an outcome with `float()` (the earlier `int()` truncated 0.7 to 0) and
  raises for `min_overlap < 2`; `mde_rate` raises for a `z` that is not finite and positive, and
  `psr_persistence` for a non-finite threshold (no PSR is ever below NaN, so the run read 0).
- `separate`'s `strength` is None when the AUC is unknown (was 0.0, tied with no separation), and
  `rank_features` sorts those features last.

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
