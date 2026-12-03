"""The runtime-override ledger: who moved an OPERATIONAL value, when and why, and the watch that says
the ledger still tells the truth. Standard library (plus the watch contract).

THE SHAPE. A consumer keeps its operational knobs in ordinary tables the operator writes while the
system runs (on/off switches, caps, budgets). An AFTER trigger on each table appends one ledger row
per CHANGED operational column on every write path -- endpoint, reconcile, hand SQL -- so the newest
ledger row per `(domain, knob)` is the value in force: `domain` = the table (`schema.table`), `knob`
= `<row key>.<column>` (a composite key joined with `.`), `value` = the column as jsonb (JSON null = a
NULL column, SQL NULL = the row was deleted). The trigger reads WHO and WHY from two
transaction-local settings the writer sets in the same transaction (`OverrideLedgerStore.attribute`);
a write that set neither lands as `<UNATTRIBUTED_PREFIX><login role>`.

`LedgerSpec` holds every name as an argument: the ledger table, the tables and their key/operational
columns, the trigger name, the two setting names, the baseline actor. The DDL is the consumer's
migration; `store.ledger_ddl(spec)` documents the shape the store expects.

THE WATCH (`judge`):
  * an audit trigger missing from a table, DISABLED, or carrying other columns than the spec -> DOWN:
    writes are landing with no history;
  * a table value that differs from its newest ledger row -> DOWN: a write bypassed the trigger
    (disabled trigger, `session_replication_role = replica`, a restore);
  * a write in the window with no actor -> WARN: hand SQL, or a code path that forgot to attribute.
    Never a page -- the value is recorded, only the "who" is missing.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from platform_kit.sqlkit import identifier, qualified
from platform_kit.watch.spec import Probe, Status

#: the set_by prefix the audit trigger writes when no actor was attributed. Reserved: an actor may not claim it.
UNATTRIBUTED_PREFIX = "sql:"

_SETTING = re.compile(r"^[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*$")

#: table -> (row-key columns, operational columns): the arguments each audit trigger is created with
Operational = Mapping[str, tuple[tuple[str, ...], tuple[str, ...]]]


@dataclasses.dataclass(frozen=True)
class OverrideActor:
    """Who moved an operational value and why. `set_by` may not claim the unattributed mark."""

    set_by: str
    reason: str

    def __post_init__(self) -> None:
        if not self.set_by.strip() or not self.reason.strip():
            raise ValueError("an override actor needs a non-empty set_by and reason")
        if self.set_by.startswith(UNATTRIBUTED_PREFIX):
            raise ValueError(
                f"set_by {self.set_by!r}: the {UNATTRIBUTED_PREFIX!r} prefix is the "
                "trigger's mark for an UNATTRIBUTED write, never an actor"
            )

    @classmethod
    def code(cls, writer: str, reason: str) -> OverrideActor:
        """A code path that writes an operational value itself (a reconcile seeding a default)."""
        return cls(f"code:{writer}", reason)


@dataclasses.dataclass(frozen=True)
class LedgerSpec:
    """Every name the ledger, its store and its watch use. All validated: they are interpolated into SQL.

    `ledger`        the append-only ledger table (`schema.table`).
    `tables`        {table: (row-key columns, operational columns)}, the trigger arguments. The row-key
                    columns must be NOT NULL: the trigger joins the key with `string_agg`, which skips a
                    NULL part, and the ledger's `knob` is NOT NULL. Frozen at construction (a copy).
    `trigger`       the audit trigger's name on each table (and its function's, in the ledger's schema).
    `set_by_setting` / `reason_setting`   the transaction-local settings the trigger reads (`ns.name`).
    `baseline_actor` the `set_by` of the rows a migration seeded at the ledger's start (not a change);
                    None when there is no baseline.
    `window_h`      the unattributed-write window the watch reads."""

    ledger: str
    tables: Operational
    set_by_setting: str
    reason_setting: str
    trigger: str = "config_override_audit"
    baseline_actor: str | None = None
    window_h: int = 24

    def __post_init__(self) -> None:
        qualified(self.ledger, "override ledger table")
        if not self.tables:
            raise ValueError("a ledger spec needs at least one operational table")
        frozen: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {}
        for table, (keys, cols) in self.tables.items():
            qualified(table, "operational table")
            for c in (*keys, *cols):
                identifier(c, f"{table}: column")
            if not keys or not cols:
                raise ValueError(f"{table}: needs at least one row-key column and one operational column")
            frozen[table] = (tuple(keys), tuple(cols))
        # a copy nobody can mutate: the names were validated here and are interpolated later
        object.__setattr__(self, "tables", MappingProxyType(frozen))
        identifier(self.trigger, "trigger")
        for s in (self.set_by_setting, self.reason_setting):
            if not _SETTING.match(s):
                raise ValueError(f"setting {s!r} must be a lower-case `namespace.name`")
        if self.window_h <= 0:
            raise ValueError(f"window_h {self.window_h} must be positive")


def trigger_faults(spec: LedgerSpec, triggers: list[dict[str, Any]]) -> list[str]:
    """What is wrong with the audit triggers vs the spec (empty = all armed). `triggers` = the
    catalog's rows: {tbl, enabled ('D' = disabled), args (the escape-encoded tgargs)}. Pure."""
    got = {t["tbl"]: t for t in triggers}
    faults: list[str] = []
    for tbl, (keys, cols) in spec.tables.items():
        t = got.get(tbl)
        if t is None:
            faults.append(f"{tbl}: no {spec.trigger} trigger")
            continue
        if t.get("enabled") == "D":
            faults.append(f"{tbl}: {spec.trigger} trigger is DISABLED")
        args = [a for a in str(t.get("args") or "").split("\\000") if a]
        if args != [",".join(keys), *cols]:
            faults.append(f"{tbl}: trigger args {args} != {[','.join(keys), *cols]}")
    return faults


def judge(
    spec: LedgerSpec,
    triggers: list[dict[str, Any]],
    diverged: list[dict[str, Any]],
    unattributed: list[dict[str, Any]],
) -> Probe:
    """The ledger watch's verdict over one read of the catalog and the ledger (see the module docstring)."""
    faults = trigger_faults(spec, triggers)
    metrics: dict[str, Any] = {
        "triggers": len(triggers),
        "diverged": len(diverged),
        "unattributed": len(unattributed),
        "diverged_knobs": [f"{d['domain']}:{d['knob']}" for d in diverged[:20]],
    }
    if faults or diverged:
        msg = faults + [f"{d['domain']} {d['knob']}: table {d['live']} != ledger {d['ledger']}" for d in diverged[:8]]
        return Probe(
            Status.DOWN,
            "runtime-override ledger does not match what is in force: " + "; ".join(msg),
            metrics,
            subjects={m: m for m in msg},
        )
    if unattributed:
        named = sorted({f"{u['domain']}:{u['knob']} by {u['set_by']}" for u in unattributed})
        return Probe(
            Status.WARN,
            f"{len(unattributed)} operational write(s) in {spec.window_h}h set no actor: " + ", ".join(named[:8]),
            metrics,
        )
    return Probe(
        Status.OK,
        f"{len(triggers)} audit triggers armed; every operational value matches its newest {spec.ledger} row",
        metrics,
    )


def _iso(r: dict[str, Any]) -> dict[str, Any]:
    return {**r, "set_at": r["set_at"].isoformat() if r.get("set_at") else None}


def listing(active: list[dict[str, Any]], recent: list[dict[str, Any]], probe: Probe, *, hours: int) -> dict[str, Any]:
    """The ledger as an operator reads it: `active` = the newest row per knob still in force (a SQL
    NULL newest value = the row was deleted, so not in force), `recent` = every write in the window,
    `knobs_by_domain`, and `audit` = the watch's verdict computed on the same read, so the list and
    the verdict cannot disagree. `set_at` is ISO text."""
    by_domain: dict[str, int] = {}
    in_force = [r for r in active if r["value"] is not None]
    for r in in_force:
        by_domain[r["domain"]] = by_domain.get(r["domain"], 0) + 1
    return {
        "active": [_iso(r) for r in in_force],
        "recent": [_iso(r) for r in recent],
        "window_h": hours,
        "knobs_by_domain": by_domain,
        "audit": {"status": probe.status.value, "detail": probe.detail},
    }


__all__ = ["UNATTRIBUTED_PREFIX", "LedgerSpec", "Operational", "OverrideActor", "judge", "listing", "trigger_faults"]
