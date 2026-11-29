# honesty-stats

Statistics that keep an evaluation honest. Each module answers one way a reported result can
mislead, and each returns `None` (never a number that only looks like one) when the data cannot
define the answer. The package scores; it never fits a model. It depends on numpy and scipy only.

```python
from honesty_stats import pbo, sharpe

# 40 candidate configurations, scored on 500 periods. Was the best one luck?
best = max(range(40), key=lambda n: sharpe.sharpe(column(n)))
sharpe.deflated_sharpe(
    sharpe.sharpe(column(best)), t_eff=500, sharpes=[sharpe.sharpe(column(n)) for n in range(40)]
)  # P(its true Sharpe ratio beats the best of 40 null trials)
pbo.cscv_pbo(matrix)["pbo"]  # how often the in-sample best lands below the out-of-sample median
```

| module | the question | method |
|---|---|---|
| `sharpe` | does the best of N trials beat what N null trials would produce? | Probabilistic / Deflated Sharpe Ratio, minimum track-record length (Bailey and Lopez de Prado) |
| `pbo` | how often is the in-sample best below the out-of-sample median? | combinatorially symmetric cross-validation (CSCV) |
| `purged_cv` | did a training fold see a test label, or its tail? | purged and embargoed combinatorial cross-validation (CPCV), with the path count apart from the split count |
| `conformal` | does the interval cover what it claims, per group, at this n? | Mondrian split-conformal intervals and binary label sets, with held-out coverage beside nominal |
| `multitest` | which of a family of p-values survive? | Benjamini-Yekutieli (any dependence) or Benjamini-Hochberg |
| `agreement` | do two labellers agree beyond chance? | Cohen's kappa with its interval, Gwet's AC1 |
| `forecast` | how good were these probabilities, and better than what? | Brier and log scores, reliability, Murphy's decomposition, skill over a per-event reference with a cluster bootstrap, a time-ordered replay that learns an outcome only once it was known |
| `basic` | the small-sample pieces | Wilson interval, Brier score, Student-t interval, Sharpe ratio, OLS slope |

Where a library already does the job, the module uses it (`scipy.stats.binomtest` for the Wilson
interval, `scipy.stats.t` for the mean interval, `scipy.stats.norm` under the Sharpe tests), and
each module's docstring names the libraries checked and why a function stays its own.

## Conventions

- **Unknown is `None`, never `0`.** A Sharpe ratio of a flat series, an interval from too few
  points, a skill against a perfect reference: each is `None`.
- **Effective counts.** `t_eff` in `sharpe` is the effective number of observations; pass an
  overlap-corrected count when the observations overlap.
- **Seeded.** The one resampling function (`forecast.skill.brier_skill`) takes a seed, so a re-run
  over the same data is identical.
- **Plain JSON results** where a result is stored: the dict results are `TypedDict`s.

## Install

Pin a release tag of this package. The source sits in a subdirectory of the workspace repository:

```toml
# uv
[tool.uv.sources]
honesty-stats = { git = "https://github.com/mjdevaccount/groundwork", tag = "honesty-stats-v0.1.0", subdirectory = "packages/honesty-stats" }
```

```text
# pip / PEP 508
honesty-stats @ git+https://github.com/mjdevaccount/groundwork@honesty-stats-v0.1.0#subdirectory=packages/honesty-stats
```
