"""Statistics that keep an evaluation honest.

Each module answers one way a reported result can mislead:

- `sharpe`: a ratio picked as the best of many trials must clear the maximum a null would produce
  (the Probabilistic and Deflated Sharpe Ratios, the minimum track-record length).
- `pbo`: how often the in-sample best lands below the out-of-sample median (CSCV).
- `purged_cv`: folds whose training data never saw a test label (purge) or its tail (embargo).
- `conformal`: finite-sample intervals and label sets with a coverage guarantee, per group.
- `multitest`: which of a family of p-values survive false-discovery control; the expected maximum of
  N null z-scores.
- `trials`: how many INDEPENDENT trials a correlated search was worth.
- `rank`: rank correlation, its t statistic on an effective count, the bar a selected one clears,
  and its stability across purged walk-forward folds.
- `sequential`: Wald's SPRT on win/loss counts, the minimum detectable rate, pre-registered looks,
  and a one-sided CUSUM of a shortfall.
- `proportions`: the lift of one proportion over a control's, and the bar a sentinel's luck sets.
- `separation`: how far apart one feature's values sit in two labelled groups (rank AUC, Cohen's d).
- `dependence`: how many independent observations an autocorrelated series is worth; block lengths
  and intervals that widen with the dependence.
- `sample_weighting`: the effective count and weights of OVERLAPPING labels (average uniqueness).
- `cluster_auc`: an AUC whose interval resamples clusters, not rows.
- `coverage`: whether a sampled window is whole, or a fragment that looks like a quiet one.
- `snooping` and `mcs` (`[arch]` extra): SPA, StepM and the Model Confidence Set over models graded
  on the same rows.
- `agreement`: chance-corrected agreement of two labellers.
- `baseline`: a hit rate over the rate luck earns on the same items (an independence or a placebo
  baseline), with a cluster-bootstrap interval.
- `investing`: alpha-investing, a session's error budget that every look spends and only a gated
  discovery refills.
- `verdict`: the fixed ladders a graded answer and a searched family may be called by.
- `forecast`: proper scores of probability forecasts, skill over a reference, a time-ordered replay.
- `basic`: the small-sample pieces under them (Wilson interval, Brier score, t interval, Sharpe ratio).

The package scores; it never fits a model. Unknown is None, never 0.

Importing the package loads none of its modules: each loads on first attribute access (PEP 562), so
`import honesty_stats` costs neither scipy nor arch. `arch` is imported only inside the functions
that need it.
"""

from __future__ import annotations

import importlib
from importlib.metadata import version
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from honesty_stats import (
        agreement,
        baseline,
        basic,
        cluster_auc,
        conformal,
        coverage,
        dependence,
        forecast,
        investing,
        mcs,
        multitest,
        pbo,
        proportions,
        purged_cv,
        rank,
        sample_weighting,
        separation,
        sequential,
        sharpe,
        snooping,
        trials,
        verdict,
    )

#: The submodules, loaded on first access.
_SUBMODULES = frozenset(
    {
        "agreement",
        "baseline",
        "basic",
        "cluster_auc",
        "conformal",
        "coverage",
        "dependence",
        "forecast",
        "investing",
        "mcs",
        "multitest",
        "pbo",
        "proportions",
        "purged_cv",
        "rank",
        "sample_weighting",
        "separation",
        "sequential",
        "sharpe",
        "snooping",
        "trials",
        "verdict",
    }
)

__all__ = [
    "__version__",
    "agreement",
    "baseline",
    "basic",
    "cluster_auc",
    "conformal",
    "coverage",
    "dependence",
    "forecast",
    "investing",
    "mcs",
    "multitest",
    "pbo",
    "proportions",
    "purged_cv",
    "rank",
    "sample_weighting",
    "separation",
    "sequential",
    "sharpe",
    "snooping",
    "trials",
    "verdict",
]

__version__: str = version("honesty-stats")


def __getattr__(name: str) -> object:
    """Load a submodule on first access (PEP 562)."""
    if name in _SUBMODULES:
        return importlib.import_module(f"{__name__}.{name}")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(__all__)
