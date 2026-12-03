"""Background policy drift: the retention/compression policies the migrations DECLARE vs the ones the
database RUNS (TimescaleDB's `add_*_policy` / `remove_*_policy` jobs).

WHY. Such a policy is a row in the extension's catalog, inside the data directory, while the
migration ledger is ordinary table data. After a restore or an upgrade the two can disagree, and
the ledger is the one that lies: it says "applied", so the migrator never re-runs the file and the
policy is gone for good.

THE DECLARATION IS THE MIGRATIONS, REPLAYED IN ORDER, never a hand-kept list (the thing that rots)
and never a count. A later `remove_` out-votes an earlier `add_`: a tree that removed retention ON
PURPOSE must not be told to restore it, which would delete the history it chose to keep while
looking like a fix. A `DROP TABLE` retires every policy on the name (the drop took the jobs with
it). A commented line is documentation (a DOWN section written as comments), never a declaration.
`add_columnstore_policy` is the newer spelling of compression and counts as it.

THREE STATES, because they need three responses (`compare`):
  missing            declared, the table EXISTS, nothing running: the real loss
  stale_declaration  declared on a name no hypertable answers to: a rename or drop left it dangling
  extra              running, declared by NO migration: a retention job nobody wrote down
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from platform_kit.sqlkit.migrations.files import NAME_PATTERN, discover
from platform_kit.watch.spec import Probe, Status

if TYPE_CHECKING:
    import pathlib
    from collections.abc import Awaitable, Callable

KINDS: tuple[str, ...] = ("retention", "compression")
#: The job procedure names that are user policies, by kind. The extension's own housekeeping jobs
#: are declared by no migration and are excluded by construction rather than by a deny-list.
KIND_FOR_PROC: dict[str, str] = {"policy_retention": "retention", "policy_compression": "compression"}

_POLICY_RX = re.compile(r"\b(add|remove)_(retention|compression|columnstore)_policy\s*\(\s*'([^']+)'", re.IGNORECASE)
#: `DROP TABLE [IF EXISTS] s.a, s.b [CASCADE]` on one line.
_DROP_RX = re.compile(r"\bDROP\s+TABLE\s+(?:IF\s+EXISTS\s+)?([^;]+)", re.IGNORECASE)
_DROP_TAIL_RX = re.compile(r"\s+(CASCADE|RESTRICT)\s*$", re.IGNORECASE)


def _kind(word: str) -> str:
    return "compression" if word.lower() in ("compression", "columnstore") else "retention"


def _dropped_names(target: str) -> list[str]:
    """`s.a, s.b CASCADE` -> ['s.a', 's.b']; quotes stripped, lower-cased as policy calls spell it."""
    return [n.strip().strip('"').lower() for n in _DROP_TAIL_RX.sub("", target).split(",") if n.strip()]


def declared_policies(migrations_dir: pathlib.Path, *, pattern: re.Pattern[str] = NAME_PATTERN) -> dict[str, set[str]]:
    """The END STATE the migrations declare: {kind: {schema.table}}, replayed in version order."""
    out: dict[str, set[str]] = {k: set() for k in KINDS}
    if not migrations_dir.is_dir():
        return out
    for f in discover(migrations_dir, pattern=pattern):
        try:
            body = f.path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in body.splitlines():
            if line.lstrip().startswith("--"):
                continue
            for verb, word, table in _POLICY_RX.findall(line):
                bucket = out[_kind(word)]
                if verb.lower() == "add":
                    bucket.add(table)
                else:
                    bucket.discard(table)
            for target in _DROP_RX.findall(line):
                for table in _dropped_names(target):
                    for bucket in out.values():
                        bucket.discard(table)
    return out


def compare(
    declared: dict[str, set[str]], live: dict[str, set[str]], hypertables: set[str] | None = None
) -> dict[str, Any]:
    """PURE: missing / stale_declaration / extra per kind, plus the counts. Without a hypertable list
    everything absent reads as missing: over-reporting is the safe direction for a durability check."""
    known = bool(hypertables)
    ht = hypertables or set()
    missing: dict[str, list[str]] = {}
    stale: dict[str, list[str]] = {}
    for k, want in declared.items():
        gone = want - live[k]
        missing[k] = sorted(t for t in gone if not known or t in ht)
        stale[k] = sorted(t for t in gone if known and t not in ht)
    extra = {k: sorted(live[k] - declared[k]) for k in declared}
    return {
        "missing": {k: v for k, v in missing.items() if v},
        "stale_declaration": {k: v for k, v in stale.items() if v},
        "extra": {k: v for k, v in extra.items() if v},
        "n_declared": {k: len(v) for k, v in declared.items()},
        "n_live": {k: len(v) for k, v in live.items()},
    }


def _lines(by_kind: dict[str, list[str]]) -> str:
    return " | ".join(f"{k}: {', '.join(v)}" for k, v in by_kind.items())


def judge(out: dict[str, Any]) -> Probe:
    """PURE: missing -> WARN; extra -> WARN; stale only -> INSUFFICIENT (said out loud, never pages);
    else OK."""
    if out["missing"]:
        return Probe(
            Status.WARN,
            "declared by a migration but ABSENT from the catalog — the ledger says applied, so "
            "the migrator will never re-run it: " + _lines(out["missing"]),
            out,
        )
    if out["extra"]:
        return Probe(Status.WARN, "running but declared by NO migration — a policy nobody wrote down: "
                     + _lines(out["extra"]), out)  # fmt: skip
    if out["stale_declaration"]:
        return Probe(
            Status.INSUFFICIENT,
            "declared on a table that no longer exists under that name (a rename or a drop "
            "left the migration dangling): " + _lines(out["stale_declaration"]),
            out,
        )
    return Probe(
        Status.OK,
        f"{out['n_live']['retention']} retention + {out['n_live']['compression']} compression "
        f"policies match the migrations",
        out,
    )


async def probe(
    migrations_dir: pathlib.Path,
    read_live: Callable[[], Awaitable[dict[str, set[str]]]],
    read_hypertables: Callable[[], Awaitable[set[str]]],
    *,
    pattern: re.Pattern[str] = NAME_PATTERN,
) -> Probe:
    """The watch body: INSUFFICIENT when the tree cannot be read (cannot judge is not clean), UNKNOWN
    when the database cannot, else `judge(compare(...))`. The two reads are e.g.
    `catalog_store.live_policies` / `catalog_store.hypertables` bound to a session."""
    if not migrations_dir.is_dir():
        return Probe(
            Status.INSUFFICIENT,
            f"{migrations_dir.name}/ not readable at {migrations_dir} — cannot compare declared "
            f"policies against the catalog",
            {},
        )
    try:
        declared = declared_policies(migrations_dir, pattern=pattern)
        live = await read_live()
        hypertables = await read_hypertables()
    except Exception as exc:  # blind is fail, never a clean bill
        return Probe(Status.UNKNOWN, f"could not read policy state ({type(exc).__name__}: {exc})", {})
    return judge(compare(declared, live, hypertables))
