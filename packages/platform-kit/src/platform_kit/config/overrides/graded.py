"""Which configuration shaped a graded row: the config stamp, and the watch for a row written without it.

A GRADED table is one whose rows are later scored (a decision tape, a run ledger). Each row carries
a `config_fp`, and a versions table says what every fingerprint MEANS, so a grade can always name
the configuration that produced it.

THE STAMP SET is derived from the declarations, never hand-listed: every domain with at least one
knob whose `affects` names the table (`domains_for`). `stamp(...)` builds those domains FRESH (a
cached copy would show the boot's values), keeps the fingerprinted classes only (tunable / policy /
operational / sealed -- moving a host or rotating a secret never forks a grade), and returns

  * `fp`     -- `platform_kit.stamp.fingerprint({"set": table, "values": values})`;
  * `values` -- {domain: {knob: value}}, what the versions table stores so the fp resolves.

The writer records the stamp (`store.ConfigVersionStore.record`) in the SAME transaction as the
stamped row: a stamp that cannot be resolved is worse than no row.

THE WATCH (`judge_unstamped`), per graded table over a window:
  * a row written AFTER the table's stamp shipped (its first versions row) with a NULL fp -> DOWN;
  * a fp with no versions row -> DOWN: a stamp that does not resolve;
  * an unstamped row in the last HOUR while the table has NO versions row at all -> DOWN: the image
    writing it does not stamp. Only the last hour: a deploy outside the session still has that day's
    pre-stamp rows in the window -- history (unknown), not a fault;
  * no rows in the window -> OK carrying 0 (a quiet table; a producer watch owns "the writer stopped").
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from platform_kit.stamp import fingerprint as _fp
from platform_kit.watch.spec import Probe, Status

from ..knobs import FINGERPRINTED, Domain, meta
from ..render import effective


@dataclass(frozen=True, slots=True)
class Stamp:
    """One graded table's configuration NOW: the fingerprint to write and the values it stands for."""

    table: str
    fp: str
    values: dict[str, dict[str, Any]]
    git_sha: str | None


def domains_for(domains: Sequence[type[Domain]], table: str) -> tuple[type[Domain], ...]:
    """The domains with at least one knob declaring `affects=(table, ...)`."""
    return tuple(
        d for d in domains if any(table in ((meta(i) or {}).get("affects") or ()) for i in d.model_fields.values())
    )


def stamp(domains: Sequence[type[Domain]], table: str, *, stamped: Collection[str], git_sha: str | None) -> Stamp:
    """The config fingerprint + values in force NOW for rows of `table`. `stamped` = the graded tables
    the caller stamps (a table outside it is a ValueError); `git_sha` = the code version, None when unknown."""
    if table not in stamped:
        raise ValueError(f"{table} is not a stamped table")
    values: dict[str, dict[str, Any]] = {}
    for cls in domains_for(domains, table):
        values[cls.domain] = {e.name: e.value for e in effective(cls()) if e.cls in FINGERPRINTED}
    return Stamp(table=table, fp=_fp({"set": table, "values": values}), values=values, git_sha=git_sha)


def judge_unstamped(
    audits: Mapping[str, Mapping[str, Any]], *, versions_table: str, fp_column: str = "config_fp"
) -> Probe:
    """`audits` = {table: ConfigVersionStore.audit(table)}; `versions_table` and `fp_column` name the
    versions table and the stamp column in the verdict. Pure."""
    bad: dict[str, str] = {}
    for table, a in audits.items():
        after, unresolved = int(a.get("unstamped_after") or 0), int(a.get("unresolved") or 0)
        recent = int(a.get("unstamped_recent") or 0)
        if recent and a.get("stamp_since") is None:
            bad[table] = (
                f"{table}: {recent} unstamped row(s) in the last hour and no {versions_table} row "
                "-- the writer does not stamp"
            )
        elif after:
            bad[table] = f"{table}: {after} row(s) written after the stamp shipped carry NULL {fp_column}"
        elif unresolved:
            bad[table] = f"{table}: {unresolved} row(s) carry a {fp_column} {versions_table} cannot resolve"
    metrics: dict[str, Any] = {
        t: {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in a.items()} for t, a in audits.items()
    }
    if bad:
        return Probe(Status.DOWN, "; ".join(bad.values()), metrics, subjects=bad)
    return Probe(
        Status.OK,
        f"{len(audits)} graded table(s) stamped: "
        + ", ".join(
            f"{t} {int(a.get('rows') or 0)} rows/{int(a.get('fingerprints') or 0)} fp" for t, a in audits.items()
        ),
        metrics,
    )


__all__ = ["Stamp", "domains_for", "judge_unstamped", "stamp"]
