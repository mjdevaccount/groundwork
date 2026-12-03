"""The runtime side of typed config, beside `config.knobs`: what is in force, who moved it, and which
configuration shaped a graded row. Extra `[config]`; `overrides.store` also needs `[sql]`.

    ledger   the runtime-override ledger: `OverrideActor` (who/why), `LedgerSpec` (every table, trigger
             and setting name, as arguments), `judge()` (the attribution watch: a missing or disabled
             trigger or a ledger out of step with its tables -> DOWN, an unattributed write -> WARN)
             and `listing()` (the ledger as the operator reads it, with that verdict).
    view     `view(domains)`: every knob's effective value and the layer that supplied it, the
             fingerprints and the source roll-ups; `judge_drift()`: a TUNABLE the deployment sets by
             env, held against the consumer's declared overrides.
    graded   the config stamp on graded rows: `domains_for()` (derived from `affects`), `stamp()`
             (fingerprint + values), and `judge_unstamped()` (a row written without its stamp, or a
             stamp that does not resolve).
    store    (`[sql]`) `OverrideLedgerStore`, `ConfigVersionStore`, `FlagStore`, and the DDL each expects.

Importing this package loads no SQL module. The watch ids, the watch registration and the DDL are
the consumer's; the verdict sentences name the consumer's tables through the arguments.

TELEMETRY: the two watches ARE the telemetry of this plane -- a write that lands with no history,
no actor, or no stamp is otherwise silent. A consumer registers `ledger.judge` and
`graded.judge_unstamped` as watchdogs and lands their verdicts where its other watches land.
"""

from __future__ import annotations

from .graded import Stamp, domains_for, judge_unstamped, stamp
from .ledger import UNATTRIBUTED_PREFIX, LedgerSpec, Operational, OverrideActor, judge, listing, trigger_faults
from .view import Declared, judge_drift, view

__all__ = [
    "UNATTRIBUTED_PREFIX",
    "Declared",
    "LedgerSpec",
    "Operational",
    "OverrideActor",
    "Stamp",
    "domains_for",
    "judge",
    "judge_drift",
    "judge_unstamped",
    "listing",
    "stamp",
    "trigger_faults",
    "view",
]
