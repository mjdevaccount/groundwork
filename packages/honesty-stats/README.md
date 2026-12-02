# honesty-stats

Statistics that keep an evaluation honest. Each module answers one way a reported result can
mislead, and each returns `None` (never a number that only looks like one) when the data cannot
define the answer. The package scores; it never fits a model. It depends on numpy and scipy; the data-snooping
procedures and the stationary-bootstrap intervals need the `[arch]` extra.

```python
from honesty_stats import pbo, sharpe

# 40 candidate configurations, scored on 500 periods. Was the best one luck?
srs = [s for n in range(40) if (s := sharpe.sharpe(column(n))) is not None]  # None: a flat column
sharpe.deflated_sharpe(max(srs), t_eff=500, sharpes=srs, n_trials=40)
# P(its true Sharpe ratio beats the best of 40 null trials)
pbo.cscv_pbo(matrix)["pbo"]  # how often the in-sample best lands below the out-of-sample median
```

| module | the question | method |
|---|---|---|
| `sharpe` | does the best of N trials beat what N null trials would produce? | Probabilistic / Deflated Sharpe Ratio, minimum track-record length (Bailey and Lopez de Prado); how long a live PSR has sat below a floor |
| `pbo` | how often is the in-sample best below the out-of-sample median? | combinatorially symmetric cross-validation (CSCV) |
| `purged_cv` | did a training fold see a test label, or its tail? | purged and embargoed combinatorial cross-validation (CPCV), with the path count apart from the split count |
| `conformal` | does the interval cover what it claims, per group, at this n? | Mondrian split-conformal intervals and binary label sets, with held-out coverage beside nominal |
| `multitest` | which of a family of p-values survive, and what bar does a best-of-N clear? | Benjamini-Yekutieli (any dependence) or Benjamini-Hochberg; q-values; the expected maximum of N null z-scores |
| `trials` | how many INDEPENDENT trials was a correlated search worth? | Galwey's eigenvalue effective number of tests; Harvey-Liu `N^(1 - rho_bar)` from the mean overlap correlation |
| `rank` | is a rank correlation distinguishable from luck, on an effective count? | Spearman (weighted), its t statistic and Student-t p, the minimum track-record length, the expected maximum over N trials, Fisher's r-to-z difference, sign and rank agreement between two estimates, purged walk-forward fold stability (ICIR, sign consistency, a locked holdout) |
| `dependence` | how many independent observations is an autocorrelated series worth? | Bartlett variance-inflation counts, the Politis-White block length; stationary-bootstrap mean intervals (`[arch]`) |
| `sample_weighting` | how many independent labels do OVERLAPPING labels carry? | average uniqueness (Lopez de Prado), weighted rate and Brier score |
| `cluster_auc` | how wide is an AUC when rows share clusters? | Mann-Whitney AUC (stratified on request) with a cluster bootstrap that refuses too few clusters |
| `coverage` | is a sampled window whole, or a fragment that looks quiet? | a fail-closed classifier: truncated, overrun, sparse, complete, unknown |
| `snooping` (`[arch]`) | does the best of K models beat a benchmark after the search? which ones do? | Hansen SPA, Romano-Wolf StepM, both studentized once |
| `mcs` (`[arch]`) | which models cannot be told from the best? did the sample have the power to say? | Hansen-Lunde-Nason Model Confidence Set (range statistic), a sentinel power check |
| `agreement` | do two labellers agree beyond chance? | Cohen's kappa with its interval, Gwet's AC1 |
| `baseline` | is a hit rate above what luck earns on the SAME items? | the excess over an independence baseline (Cohen's expected agreement per stratum) or a placebo baseline (re-paired items), with a cluster-bootstrap percentile interval |
| `forecast` | how good were these probabilities, and better than what? | Brier and log scores, reliability, Murphy's decomposition, skill over a per-event reference with a cluster bootstrap, a time-ordered replay that learns an outcome only once it was known |
| `sequential` | can a test stop now, at stated error rates? what can this sample detect at all? | Wald's SPRT on win/loss counts, the minimum detectable rate, pre-registered looks, Page's one-sided CUSUM |
| `proportions` | is a pool's rate above its control's, and above what a known-null sentinel reaches by luck? | unpooled Wald lift with a one-sided p, a seeded bootstrap bar of the sentinel's mean lift |
| `separation` | which feature's values sit apart in two labelled groups, and which way? | rank AUC (Mann-Whitney), Cohen's d, ranked |
| `investing` | how many more looks can a session afford before a find is luck? | Foster-Stine alpha-investing: a wealth every look spends and only a gated discovery refills; the ledger stops a session at its floor |
| `verdict` | what may a graded result be called? | two fixed ladders: one answer's tier (`insufficient`, `no_edge`, `interesting`, `promotable` only through a gate) and a searched family's verdict (`supported`, `refuted`, `inconclusive`) |
| `basic` | the small-sample pieces | Wilson interval, Brier score, Student-t interval, Sharpe ratio, OLS slope, drawdown and time under water |

Where a library already does the job, the module uses it (`scipy.stats.binomtest` for the Wilson
interval, `scipy.stats.t` for the mean interval, `scipy.stats.norm` under the Sharpe tests), and
each module's docstring names the libraries checked and why a function stays its own.

## Conventions

- **Unknown is `None`, never `0`.** A Sharpe ratio of a flat series, an interval from too few
  points, a skill against a perfect reference: each is `None`.
- **Effective counts.** `t_eff` in `sharpe` is the effective number of observations; pass an
  overlap-corrected count when the observations overlap.
- **Seeded.** Every resampling function takes a seed, so a re-run over the same data is identical.
- **Cheap to import.** `import honesty_stats` loads no submodule (each loads on first access), and the
  newer modules import scipy and arch inside the functions that need them.
- **Plain JSON results** where a result is stored: the dict results are `TypedDict`s.

## Install

Pin a release tag of this package. The source sits in a subdirectory of the workspace repository:

```toml
# uv
[tool.uv.sources]
honesty-stats = { git = "https://github.com/mjdevaccount/groundwork", tag = "honesty-stats-v0.5.0", subdirectory = "packages/honesty-stats" }
```

```text
# pip / PEP 508
honesty-stats @ git+https://github.com/mjdevaccount/groundwork@honesty-stats-v0.5.0#subdirectory=packages/honesty-stats
# with the data-snooping procedures
honesty-stats[arch] @ git+https://github.com/mjdevaccount/groundwork@honesty-stats-v0.5.0#subdirectory=packages/honesty-stats
```
