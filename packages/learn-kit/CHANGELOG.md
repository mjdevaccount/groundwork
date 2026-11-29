# Changelog: learn-kit

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Releases are tagged
`learn-kit-vX.Y.Z`.

## [Unreleased]

## [0.1.0]

### Added

- The learning-loop core: `Example`, `Clause`, `Verdict`, `LedgerRow` and the store results;
  `gate` (clause helpers and `decide`); `loop` (`run`, `record`, `failed`); the `RunLedger`,
  `ExampleStore`, `WritableExampleStore`, `ModelRegistry` and `Loop` ports with in-memory and
  JSON-lines implementations (`stores`, `registry`); `examples` (`coverage`, `pairs`,
  `agreement`, `few_shot`).
- `forecast`: the `Forecast` / `Resolved` values, the `Calibrator` port, `PiecewiseLinear`,
  `PlattCalibrator`, `HedgeMap`, `LogitPool`, `PriorPool`, `BestVoice` and the scikit-learn
  `get_params` / `set_params` contract (`Params`).
- `adapters`, each behind its extra: `sklearn` (`IsotonicCalibrator`), `venn-abers`
  (`VennAbersCalibrator`), `river` (`RiverLogitPool`), `optuna` (walk-forward tuning of a
  combiner, a journal storage on SQLAlchemy) and `optuna-dashboard` (the study UI).

The modules arrive from llm-ports 1.35.0 (`llm_ports.learn` and the fit side of
`llm_ports.forecast`, with the four fitting adapters), unchanged in behaviour, with their suites.
What they scored with now comes from honesty-stats 0.1.0, the same code at numerical parity:
`combine.Combiner` is honesty-stats' `forecast.walk.Combiner`, the probability checks are its
`forecast.valid_p` / `finite_real`, the pools' Brier and clip are its `forecast.score`, and
`examples`' kappa and AC1 are its `agreement`. `llm_ports.learn.stats` (false-discovery control,
agreement) and the scoring half of `llm_ports.forecast` are honesty-stats', not this package's.
The MLflow ledger and registry adapter, and the conformance checks for the ledger and registry
ports, stay in llm-ports for now.

One difference a caller can see: importing the core loads numpy and scipy (honesty-stats' floor),
where the llm-ports modules were standard library only. No core module imports either directly,
and every public dataclass still resolves its annotations at runtime (`typing.get_type_hints`),
which a test holds.
