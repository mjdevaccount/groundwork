"""The fitting libraries behind the forecast and hazard seams, each under its own extra.

- `sklearn` (`[sklearn]`): `IsotonicCalibrator`, an isotonic `Calibrator`.
- `venn_abers` (`[venn-abers]`): `VennAbersCalibrator`, the small-n `Calibrator`.
- `river` (`[river]`): `RiverLogitPool`, an online logit-pool `Combiner`.
- `optuna` (`[optuna]`; the study UI `[optuna-dashboard]`): walk-forward hyperparameter search for
  a `Combiner`, and a journal storage over any SQLAlchemy engine.
- `sksurv` (`[sksurv]`): `concordance`, Harrell's C of a `hazard` fit on held-out spells.

Importing this package imports no adapter; each adapter imports its library at module scope, so
`import learn_kit.adapters.<name>` without the extra raises with the extra that fixes it.
"""

__all__: list[str] = []
