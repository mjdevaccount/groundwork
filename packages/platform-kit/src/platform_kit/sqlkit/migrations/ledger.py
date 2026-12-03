"""The migration ledger verdict: files on disk vs rows in the ledger table.

WHY. A migrator applies every file above `max(version)` and exits 0 whatever it did, so an image
carrying a migration that never ran, a row whose file is gone, and a file edited after it was
applied all read as "fine" everywhere else. This module is one classification, used twice: a CLI
prints it (`collect`) and a watch lands it (`probe`).

STATES, per version (files | rows):
  applied        file and row, sha256 matches the file's bytes
  unverifiable   file and row, row sha256 NULL: written before the ledger recorded hashes (never drift)
  edited         file and row, sha256 differs: an applied file was changed afterwards
  pending        file, no row. ABOVE the live max = the image is ahead, the migrator did not run;
                 BELOW it = numbered under the ledger's max, which a max-based migrator skips forever
  orphan         row, no file: applied from a tree this image does not carry

`contract_from` is the first version under a stricter contract (every row from it on carries a
sha256): below it a rowless file is a legacy RECORD (WARN), at or above it the same gap is an outage
(DOWN), and a row there with no sha256 means the writer skipped the columns (WARN). None = no such
line: every gap below the max is DOWN and a NULL sha256 is never a finding.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from platform_kit.sqlkit.migrations.files import NAME_PATTERN, discover, file_sha256
from platform_kit.watch.spec import Probe, Status

if TYPE_CHECKING:
    import pathlib
    import re
    from collections.abc import Awaitable, Callable

STATES: tuple[str, ...] = ("applied", "unverifiable", "edited", "pending", "orphan")
FINDING_STATES: frozenset[str] = frozenset({"pending", "orphan", "edited"})


@dataclass(frozen=True)
class FileEntry:
    version: int
    slug: str
    sha256: str


@dataclass(frozen=True)
class LedgerRow:
    version: int
    slug: str
    sha256: str | None
    applied_by: str | None


def list_files(migrations_dir: pathlib.Path, *, pattern: re.Pattern[str] = NAME_PATTERN) -> list[FileEntry]:
    """What this tree can apply, with the sha256 of each file's BYTES (what the migrator records)."""
    return [FileEntry(f.version, f.slug, file_sha256(f.path)) for f in discover(migrations_dir, pattern=pattern)]


def classify(files: list[FileEntry], rows: list[LedgerRow]) -> dict[int, str]:
    """PURE: {version: state} over files | rows."""
    by_file = {f.version: f for f in files}
    by_row = {r.version: r for r in rows}
    out: dict[int, str] = {}
    for v in sorted(set(by_file) | set(by_row)):
        f, r = by_file.get(v), by_row.get(v)
        if r is None:
            out[v] = "pending"
        elif f is None:
            out[v] = "orphan"
        elif r.sha256 is None:
            out[v] = "unverifiable"
        else:
            out[v] = "applied" if r.sha256 == f.sha256 else "edited"
    return out


def verdict(
    classes: dict[int, str], files: list[FileEntry], rows: list[LedgerRow], *, contract_from: int | None = None
) -> dict[str, Any]:
    """PURE: counts, the finding lists, and the exit code a CLI returns (1 on any finding, else 0)."""
    bundled_max = max((f.version for f in files), default=0)
    live_max = max((r.version for r in rows), default=0)
    pending = sorted(v for v, s in classes.items() if s == "pending")
    unverifiable = sorted(v for v, s in classes.items() if s == "unverifiable")
    return {
        "bundled_max": bundled_max,
        "live_max": live_max,
        "image_ahead": bundled_max > live_max,
        "pending_above_max": [v for v in pending if v > live_max],
        "pending_below_max": [v for v in pending if v <= live_max],
        "orphan": sorted(v for v, s in classes.items() if s == "orphan"),
        "edited": sorted(v for v, s in classes.items() if s == "edited"),
        "unverifiable_under_contract": (
            [] if contract_from is None else [v for v in unverifiable if v >= contract_from]
        ),
        "counts": {s: sum(1 for x in classes.values() if x == s) for s in STATES},
        "exit": 1 if any(s in FINDING_STATES for s in classes.values()) else 0,
    }


def judge(
    files: list[FileEntry],
    rows: list[LedgerRow],
    *,
    contract_from: int | None = None,
    max_silence_h: int | None = None,
    writer: str = "the migrator",
    tree: str = "migrations/",
) -> Probe:
    """PURE: a watch's reading of one classification. `writer` names what records the rows (in the
    WARN for a hashless row under the contract); `tree` names the directory in the DOWN for a
    disagreement. `max_silence_h`, when given, rides in the metrics for a staleness reader."""
    classes = classify(files, rows)
    v = verdict(classes, files, rows, contract_from=contract_from)
    if max_silence_h is not None:
        v["max_silence_h"] = max_silence_h
    if v["pending_above_max"]:
        return Probe(
            Status.DOWN,
            f"image carries {v['bundled_max']} but the ledger stops at {v['live_max']} — the "
            f"migrator did not run: pending {v['pending_above_max']}",
            v,
        )
    # A pre-contract file with no row is a RECORD, not an outage: a standing DOWN re-pages forever and
    # masks the one transition this verdict exists for. Under the contract the same gap IS the outage.
    below = v["pending_below_max"]
    v["legacy_gap"] = [] if contract_from is None else [x for x in below if x < contract_from]
    hard_gap = below if contract_from is None else [x for x in below if x >= contract_from]
    if hard_gap or v["orphan"] or v["edited"]:
        found = (("pending_below_max", hard_gap), ("orphan", v["orphan"]), ("edited", v["edited"]))
        parts = [f"{k} {val}" for k, val in found if val]
        return Probe(
            Status.DOWN,
            f"ledger and {tree} disagree — " + "; ".join(parts) + " (a file below the live "
            "max is never applied; an orphan row has no file; an edited file is not what ran)",
            v,
        )
    if v["unverifiable_under_contract"] or v["legacy_gap"]:
        warn: list[str] = []
        if v["unverifiable_under_contract"]:
            warn.append(
                f"rows at/after {contract_from} with no sha256 ({writer} skipped the columns?): "
                f"{v['unverifiable_under_contract']}"
            )
        if v["legacy_gap"]:
            warn.append(f"legacy files never recorded, below the live max so never applied: {v['legacy_gap']}")
        return Probe(Status.WARN, "; ".join(warn), v)
    c = v["counts"]
    return Probe(
        Status.OK,
        f"{c['applied']} applied + {c['unverifiable']} legacy unverifiable, max {v['live_max']} matches the image",
        v,
    )


def report(files: list[FileEntry], rows: list[LedgerRow], *, contract_from: int | None = None) -> dict[str, Any]:
    """PURE: a CLI's answer, the classification per version beside the verdict dict (incl. `exit`)."""
    classes = classify(files, rows)
    by_file = {f.version: f for f in files}
    by_row = {r.version: r for r in rows}
    versions = []
    for v, s in sorted(classes.items()):
        row = by_row.get(v)
        slug = row.slug if v not in by_file and row is not None else by_file[v].slug
        versions.append(
            {
                "version": v,
                "state": s,
                "slug": slug,
                "applied_by": row.applied_by if row is not None else None,
                "sha256": row.sha256 if row is not None else None,
            }
        )
    return {"versions": versions, **verdict(classes, files, rows, contract_from=contract_from)}


async def probe(
    migrations_dir: pathlib.Path,
    read_rows: Callable[[], Awaitable[list[LedgerRow]]],
    *,
    pattern: re.Pattern[str] = NAME_PATTERN,
    **judge_kw: Any,
) -> Probe:
    """The watch body: INSUFFICIENT when the tree cannot be read, UNKNOWN when the ledger cannot
    (blind is never a clean bill), else `judge(..., **judge_kw)`. `read_rows` is the ledger read,
    e.g. `LedgerStore(session, ...).rows`."""
    if not migrations_dir.is_dir():
        return Probe(
            Status.INSUFFICIENT,
            f"{migrations_dir.name}/ not readable at {migrations_dir} — cannot compare the image against the ledger",
            {},
        )
    try:
        files = list_files(migrations_dir, pattern=pattern)
        rows = await read_rows()
    except Exception as exc:  # blind is fail, never a clean bill
        return Probe(Status.UNKNOWN, f"could not read the ledger ({type(exc).__name__}: {exc})", {})
    judge_kw.setdefault("tree", f"{migrations_dir.name}/")
    return judge(files, rows, **judge_kw)
