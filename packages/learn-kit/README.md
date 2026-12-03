# learn-kit

The fit side of model evaluation. A learning loop is always the same moves: read evidence, fit
or measure, hold the result to a gate, record the run. learn-kit holds the parts that do not
depend on what is learned, plus the calibrators and combiners fitted from resolved probability
forecasts. Scoring is [`honesty-stats`](../honesty-stats)' job; learn-kit sits on it, fits, and
never the reverse.

```python
from learn_kit import gate

verdict = gate.decide(
    "calibration",
    [
        gate.at_least("n", n, 30, role="floor"),  # the sample-size floor
        gate.at_least("skill_lb", skill_lb, 0.0),  # the interval's low end clears zero
        gate.at_most("ece", ece, 0.05),  # calibration error under the bar
    ],
    subject="voice-a",
)
verdict.decision  # an unknown value (None) leaves its clause unevaluated, which fails by default
# `loop.run` drives a `Loop` (evidence, fit, clauses, apply) and writes exactly one ledger row
# per run, a red one included.
```

| module | what it holds |
|---|---|
| `gate` | clause helpers (`at_least`, `at_most`, `above`, `below`, `equals`, `check`) and `decide`, the one way a verdict is reached |
| `weights` | earned weights: a trust gate, shrinkage toward 0 by sample size, signed smoothing; `tilt`, their clamped vote |
| `lifecycle` | a promoted candidate's death rules and drawdown envelope, its health read (`unmeasured` / `healthy` / `review` / `breach`), SPRT retirement, challenger rotation from a replay ranking |
| `hazard` | a discrete-time hazard from right-censored spells: Beta-ridged buckets, evidence floors per group, `hazard` / `survival` / `first_crossing` |
| `shrinkage` | `HierarchicalShrinkage`: empirical-Bayes rates and means, unit -> group -> stratum, prior strengths by the method of moments |
| `identity` | the test fingerprint: sha256 over the canonical identity fields (the same canonical JSON as platform-kit's `stamp`) |
| `loop` | `run`: evidence, fit, clauses, apply; exactly one ledger row per run; `failed` |
| `stores`, `registry` | a run ledger, an example store and a model registry, in memory or as JSON lines (on MLflow: `adapters.mlflow`) |
| `examples` | coverage per topic, agreement with a reference labeller, a balanced few-shot pick |
| `forecast` | `Forecast` / `Resolved`, `PlattCalibrator`, `PiecewiseLinear`, `HedgeMap`, `LogitPool`, `PriorPool`, `BestVoice`, the scikit-learn `get_params` contract |
| `adapters` | the fitting libraries, each behind an extra (below) |

The core is the standard library and honesty-stats. Each fitting library is an extra, imported by
its adapter alone:

| extra | adapter | what it adds |
|---|---|---|
| `sklearn` | `adapters.sklearn` | `IsotonicCalibrator`, an isotonic `Calibrator` whose map is applied without scikit-learn |
| `venn-abers` | `adapters.venn_abers` | `VennAbersCalibrator`, the small-n `Calibrator` |
| `river` | `adapters.river` | `RiverLogitPool`, an online logit-pool `Combiner` |
| `sksurv` | `adapters.sksurv` | `concordance`, Harrell's C of a `hazard` fit on held-out spells (scikit-survival) |
| `optuna` | `adapters.optuna` | walk-forward hyperparameter search for a `Combiner`; a journal storage on any SQLAlchemy engine |
| `optuna-dashboard` | `adapters.optuna` | the on-demand study UI (not in `all`) |
| `mlflow` | `adapters.mlflow` | `MlflowRunLedger` and `MlflowModelRegistry`: the run ledger and model registry on MLflow tracking and its model registry, a tracking server or a local `sqlite:///` store (a run store, not a fitting library: not in `all`) |

Where a library already does the job, the seam speaks its protocol, so its models drop in
unwrapped: a calibrator is a scikit-learn estimator (`fit(X, y)`, `predict_proba(X)`,
`get_params`), a combiner is a River classifier (`learn_one(x, y)`, `predict_proba_one(x)`).

Pin the release tag and the subdirectory (groundwork README, "Using a package"):

```toml
[tool.uv.sources]
learn-kit = { git = "https://github.com/mjdevaccount/groundwork", tag = "learn-kit-v0.4.0", subdirectory = "packages/learn-kit" }
```

A consumer that also names honesty-stats pins it at the SAME tag (`learn-kit-v0.4.0`,
subdirectory `packages/honesty-stats`), the groundwork README's "Consuming several packages".
