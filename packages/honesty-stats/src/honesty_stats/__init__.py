"""Statistics that keep an evaluation honest.

Each module answers one way a reported result can mislead:

- `sharpe`: a ratio picked as the best of many trials must clear the maximum a null would produce
  (the Probabilistic and Deflated Sharpe Ratios, the minimum track-record length).
- `pbo`: how often the in-sample best lands below the out-of-sample median (CSCV).
- `purged_cv`: folds whose training data never saw a test label (purge) or its tail (embargo).
- `conformal`: finite-sample intervals and label sets with a coverage guarantee, per group.
- `multitest`: which of a family of p-values survive false-discovery control.
- `agreement`: chance-corrected agreement of two labellers.
- `forecast`: proper scores of probability forecasts, skill over a reference, a time-ordered replay.
- `basic`: the small-sample pieces under them (Wilson interval, Brier score, t interval, Sharpe ratio).

The package scores; it never fits a model. Unknown is None, never 0.
"""

from importlib.metadata import version

from honesty_stats import agreement, basic, conformal, forecast, multitest, pbo, purged_cv, sharpe

__all__ = ["__version__", "agreement", "basic", "conformal", "forecast", "multitest", "pbo", "purged_cv", "sharpe"]

__version__: str = version("honesty-stats")
