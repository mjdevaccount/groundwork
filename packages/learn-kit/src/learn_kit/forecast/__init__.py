"""Fit probability forecasts: calibrate a voice, weigh its verbal confidence, combine voices.

A voice is anything that asserts a future event: a model, a human author, an assembler. Each
assertion is a `Forecast`; once the world settles it, a `Resolved`. Scoring what was said is
honesty-stats' job (`honesty_stats.forecast`: proper scores, skill, the time-ordered replay); this
package holds the side that FITS something from those outcomes. The seams speak standard
protocols, so outside models drop in unwrapped: calibrators and `HedgeMap` are scikit-learn
estimators (`fit(X, y)`, `predict_proba(X)`, `get_params`), combiners are River classifiers
(`learn_one(x, y)`, `predict_proba_one(x)`).

- `calibrate`: the `Calibrator` port and `PiecewiseLinear`, a fitted map applied without a
  fitting library (fitters: `adapters.sklearn`, `adapters.venn_abers`).
- `platt`: `PlattCalibrator`, a two-parameter logistic map fitted and applied without a
  fitting library; it refuses a slope that inverts the voice's ranking.
- `hedge`: `HedgeMap`, the probability each source's verbal confidence has earned.
- `combine`: `LogitPool` (the fixed baseline), `PriorPool` (shrink toward and fall back to a
  prior voice, extremize), `BestVoice` (the best-single-voice baseline) and the log-odds
  transform; `Combiner` is honesty-stats' protocol (a learned combiner: `adapters.river`).
- `Params`: the scikit-learn `get_params` / `set_params` contract, standard library only.

Invariants:
    - The standard library and honesty-stats only; every fitting library lives in an adapter
      behind an extra (enforced by an import-linter contract and the core-imports test).
"""

from learn_kit.forecast import calibrate, combine, hedge, platt
from learn_kit.forecast._estimator import Params
from learn_kit.forecast._types import Forecast, Resolution, Resolved
from learn_kit.forecast.calibrate import Calibrator, Insufficient, PiecewiseLinear
from learn_kit.forecast.combine import BestVoice, Combiner, LogitPool, PriorPool
from learn_kit.forecast.hedge import HedgeMap, HedgeRow
from learn_kit.forecast.platt import Platt, PlattCalibrator

__all__ = [
    "BestVoice",
    "Calibrator",
    "Combiner",
    "Forecast",
    "HedgeMap",
    "HedgeRow",
    "Insufficient",
    "LogitPool",
    "Params",
    "PiecewiseLinear",
    "Platt",
    "PlattCalibrator",
    "PriorPool",
    "Resolution",
    "Resolved",
    "calibrate",
    "combine",
    "hedge",
    "platt",
]
