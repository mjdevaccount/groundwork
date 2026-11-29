"""Grade probability forecasts of binary events: proper scores, skill over a reference, a time-ordered replay.

A voice is anything that states a probability for a future event (a model, a person, a pooled
combination). This package scores what was said once the world settles it; it fits nothing.

- `score`: proper scores (Brier, log score, skill over the base rate), the reliability curve, its
  calibration errors and Murphy's decomposition.
- `skill`: `brier_skill`, skill over a per-event REFERENCE forecast (a base rate, a prior), with a
  cluster-bootstrap interval.
- `walk`: `Event` and `walk_forward`, a combiner replayed in time order that learns an outcome only
  once it was known; `compare` scores several on the same events.

Invariants:
    - Standard library only.
"""

from honesty_stats.forecast import score, skill, walk
from honesty_stats.forecast._types import finite_real, valid_p
from honesty_stats.forecast.score import Bin, Decomposition, Score
from honesty_stats.forecast.skill import Skill, brier_skill
from honesty_stats.forecast.walk import Combiner, Event, compare, holdout_start, walk_forward

__all__ = [
    "Bin",
    "Combiner",
    "Decomposition",
    "Event",
    "Score",
    "Skill",
    "brier_skill",
    "compare",
    "finite_real",
    "holdout_start",
    "score",
    "skill",
    "valid_p",
    "walk",
    "walk_forward",
]
