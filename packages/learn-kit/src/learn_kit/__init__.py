"""Fit side of model evaluation: one gate, one run ledger, one loop runner, fitted forecasts.

Every learning loop is the same moves: read evidence, fit or measure, hold the result to a gate,
and record the run. This package holds the parts that do not depend on what is learned:

- values: `Example`, `Clause`, `Verdict`, `LedgerRow` (and the store results).
- `gate`: clause helpers and `decide`, the one way a verdict is reached.
- `examples`: `coverage`, `pairs`, `agreement`, `few_shot` over labelled examples (the agreement
  statistics are honesty-stats' `agreement`).
- ports: `RunLedger`, `ExampleStore`, `WritableExampleStore`, `ModelRegistry`, `Loop`; `stores`
  and `registry` implement them with the standard library; `loop.run` drives a `Loop` (evidence,
  fit, clauses, apply) and records exactly one row; `failed` says whether a run reads red.
- `forecast`: calibrators, the hedge map and combiners fitted from resolved forecasts.
- `adapters`: the fitting libraries (scikit-learn, venn-abers, River, Optuna), each behind an extra.

Scoring is honesty-stats' (the floor below this package): this package fits, honesty-stats scores
what was fitted, and never the reverse.

Invariants:
    - The core is the standard library and honesty-stats; a fitting library is imported only by
      its adapter, under its extra (an import-linter contract and the core-imports test).

Rationale: llm-ports ADR-0010, ADR-0016 (the seams to bigger engines), where this core was first
written.
"""

from importlib.metadata import version

from learn_kit import examples, forecast, gate, loop, registry, stores
from learn_kit._protocols import ExampleStore, Fit, Loop, ModelRegistry, RunLedger, WritableExampleStore
from learn_kit._types import (
    DECISIONS,
    ROLES,
    VERDICT_KEY,
    Clause,
    Decision,
    Example,
    ExamplesRead,
    LedgerRow,
    ModelVersion,
    Role,
    RowRead,
    Source,
    StoreOutcome,
    Value,
    Verdict,
    VersionRead,
    Written,
)
from learn_kit.loop import Run, failed, record, run

__all__ = [
    "DECISIONS",
    "ROLES",
    "VERDICT_KEY",
    "Clause",
    "Decision",
    "Example",
    "ExampleStore",
    "ExamplesRead",
    "Fit",
    "LedgerRow",
    "Loop",
    "ModelRegistry",
    "ModelVersion",
    "Role",
    "RowRead",
    "Run",
    "RunLedger",
    "Source",
    "StoreOutcome",
    "Value",
    "Verdict",
    "VersionRead",
    "WritableExampleStore",
    "Written",
    "__version__",
    "examples",
    "failed",
    "forecast",
    "gate",
    "loop",
    "record",
    "registry",
    "run",
    "stores",
]

__version__: str = version("learn-kit")
