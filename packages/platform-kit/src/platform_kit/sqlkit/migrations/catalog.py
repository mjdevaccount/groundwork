"""Catalog drift: the live catalog vs the fingerprint a fresh replay of the migration tree produced.

WHY. A table, column, index, constraint, view, function or grant present on ONE side only reads as
"fine" everywhere else: hand DDL on a production database, or a migration whose DO-block took a
different branch there. One deterministic listing (`catalog_store.catalog_lines`, a `kind|fqn|detail`
line per object, so a diff NAMES what differs) compared twice:

  CI    a fresh replay vs the committed snapshot: exact, no allowlist, fails on any diff.
  LIVE  a watch, vs the SAME snapshot shipped with the image, through an allowlist of
        `{match: <regex on the full line>, why: <text>}`; a matched line is COUNTED (`allowed`),
        never silent, and an entry that cannot say why it exists is refused.

THE SNAPSHOT is the listing's lines plus `#` header lines, one of which stamps the tree it was taken
at: `# snapshot-max-migration: N`. The stamp is half of the same claim as the body.

VERDICTS (`judge`): snapshot missing/unparseable -> INSUFFICIENT; the tree's highest migration above
the stamp -> INSUFFICIENT (stale snapshot); live ledger max != stamp -> INSUFFICIENT (the migrator has
not run, which is the LEDGER verdict's page: this one must not double-page); residual drift -> WARN
(a discipline breach, not an outage); otherwise OK. A status store keeps the status word; `probe`
also logs the drifted lines at WARN so a log search carries the names.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from platform_kit.sqlkit.migrations.files import NAME_PATTERN, bundled_max
from platform_kit.watch.spec import Probe, Status

if TYPE_CHECKING:
    import pathlib
    from collections.abc import Awaitable

    from platform_kit.sqlkit import EventLog

_STAMP_RX = re.compile(r"^#\s*snapshot-max-migration:\s*(\d+)\s*$")


def stamp_line(stamp: int) -> str:
    """The header line `parse_snapshot` reads the stamp from."""
    return f"# snapshot-max-migration: {stamp}"


@dataclass(frozen=True)
class AllowRule:
    match: re.Pattern[str]
    why: str


@dataclass(frozen=True)
class Drift:
    live_only: list[str]
    snapshot_only: list[str]
    allowed: list[tuple[str, str]] = field(default_factory=list)  # (line, why)

    @property
    def clean(self) -> bool:
        return not self.live_only and not self.snapshot_only


def parse_snapshot(text: str) -> tuple[int | None, list[str]]:
    """(stamp, body lines). Header lines start with `#`; blank lines are ignored."""
    stamp: int | None = None
    body: list[str] = []
    for raw in text.splitlines():
        ln = raw.rstrip("\r")
        if not ln.strip():
            continue
        if ln.startswith("#"):
            if m := _STAMP_RX.match(ln):
                stamp = int(m.group(1))
            continue
        body.append(ln)
    return stamp, body


def allow_rules(doc: Any, source: str = "allowlist") -> list[AllowRule]:
    """The rules out of a PARSED allowlist document: a list of `{match, why}`, or a mapping holding
    one under `allow`. A rule without a `why`, or whose regex does not compile, RAISES: an allowlist
    entry that cannot say why it exists is the thing this gate exists to refuse."""
    rules = doc.get("allow", []) if isinstance(doc, dict) else doc
    out: list[AllowRule] = []
    for i, r in enumerate(rules or []):
        if not isinstance(r, dict) or not r.get("match") or not str(r.get("why", "")).strip():
            raise ValueError(f"{source} entry {i}: needs `match` and a non-empty `why`")
        out.append(AllowRule(re.compile(str(r["match"])), str(r["why"]).strip()))
    return out


def load_allow(path: pathlib.Path, parse: Callable[[str], Any]) -> list[AllowRule]:
    """`allow_rules` over a file, parsed by `parse` (the caller's format: YAML, JSON). An absent
    file = no rules; an empty one too."""
    if not path.is_file():
        return []
    return allow_rules(parse(path.read_text(encoding="utf-8")) or {}, path.name)


def compare(live: list[str], snapshot: list[str], rules: list[AllowRule]) -> Drift:
    """PURE. Set difference in both directions; a line any rule matches moves to `allowed`."""
    live_s, snap_s = set(live), set(snapshot)
    live_only: list[str] = []
    snap_only: list[str] = []
    allowed: list[tuple[str, str]] = []
    for ln in sorted(live_s - snap_s):
        _bucket(ln, rules, live_only, allowed)
    for ln in sorted(snap_s - live_s):
        _bucket(ln, rules, snap_only, allowed)
    return Drift(live_only, snap_only, allowed)


def _bucket(ln: str, rules: list[AllowRule], out: list[str], allowed: list[tuple[str, str]]) -> None:
    for r in rules:
        if r.match.search(ln):
            allowed.append((ln, r.why))
            return
    out.append(ln)


@dataclass(frozen=True)
class CatalogDrift:
    """One tree's drift policy. `snapshot_name` / `allow_name` are files in the tree;
    `parse_allow` reads the allowlist's format; `regenerate_hint` ends the stale-snapshot sentence
    (how to regenerate); `ledger_owner` names the verdict that pages a migrator that has not run;
    `sample` caps the lines carried in the detail."""

    snapshot_name: str
    allow_name: str
    parse_allow: Callable[[str], Any]
    regenerate_hint: str = "regenerate it from a fresh replay"
    ledger_owner: str = "the migration ledger verdict"
    sample: int = 20
    pattern: re.Pattern[str] = NAME_PATTERN

    def judge(
        self,
        drift: Drift | None,
        *,
        stamp: int | None,
        bundled: int,
        live_max: int | None,
        n_live: int,
        n_snapshot: int,
        reason: str | None = None,
    ) -> Probe:
        """PURE verdict (module docstring). `reason` set = the snapshot could not be read."""
        m: dict[str, Any] = {
            "stamp": stamp,
            "bundled_max": bundled,
            "live_max": live_max,
            "n_live": n_live,
            "n_snapshot": n_snapshot,
        }
        if reason is not None or stamp is None:
            return Probe(
                Status.INSUFFICIENT, reason or f"{self.snapshot_name} carries no snapshot-max-migration stamp", m
            )
        if bundled > stamp:
            return Probe(
                Status.INSUFFICIENT,
                f"snapshot stale: image bundles migration {bundled}, {self.snapshot_name} was taken at "
                f"{stamp} — {self.regenerate_hint}",
                m,
            )
        if live_max != stamp:
            return Probe(
                Status.INSUFFICIENT,
                f"live ledger max {live_max} != snapshot stamp {stamp}: the migrator has not run "
                f"({self.ledger_owner} owns that page); not comparing a half-applied catalog",
                m,
            )
        if drift is None:
            raise ValueError("judge: a stamped snapshot at the live max needs a Drift to judge")
        m.update(live_only=len(drift.live_only), snapshot_only=len(drift.snapshot_only), allowed=len(drift.allowed))
        if drift.clean:
            tail = f", {len(drift.allowed)} allowlisted" if drift.allowed else ""
            return Probe(Status.OK, f"live catalog == replay snapshot at {stamp} ({n_live} objects{tail})", m)
        sample = [f"+{ln}" for ln in drift.live_only[: self.sample]] + [
            f"-{ln}" for ln in drift.snapshot_only[: self.sample]
        ]
        return Probe(
            Status.WARN,
            f"catalog drift at {stamp}: {len(drift.live_only)} live-only, "
            f"{len(drift.snapshot_only)} snapshot-only, {len(drift.allowed)} allowlisted — " + "; ".join(sample),
            m,
        )

    async def collect(
        self, migrations_dir: pathlib.Path, read_live: Callable[[], Awaitable[tuple[list[str], int | None]]]
    ) -> dict[str, Any]:
        """A CLI's and the watch's shared answer: the Probe plus every drifted line. `read_live`
        returns (sorted listing lines, live ledger max), e.g. over `catalog_store.catalog_lines`."""
        snap_path = migrations_dir / self.snapshot_name
        bundled = bundled_max(migrations_dir, pattern=self.pattern) if migrations_dir.is_dir() else 0
        if not snap_path.is_file():
            probe = self.judge(
                None,
                stamp=None,
                bundled=bundled,
                live_max=None,
                n_live=0,
                n_snapshot=0,
                reason=f"{snap_path} not readable — the image carries no snapshot",
            )
            return {"probe": probe, "live_only": [], "snapshot_only": [], "allowed": []}
        stamp, snapshot = parse_snapshot(snap_path.read_text(encoding="utf-8"))
        rules = load_allow(migrations_dir / self.allow_name, self.parse_allow)
        live, live_max = await read_live()
        drift = compare(live, snapshot, rules)
        probe = self.judge(
            drift, stamp=stamp, bundled=bundled, live_max=live_max, n_live=len(live), n_snapshot=len(snapshot)
        )
        return {"probe": probe, "live_only": drift.live_only, "snapshot_only": drift.snapshot_only,
                "allowed": drift.allowed}  # fmt: skip

    async def probe(
        self,
        migrations_dir: pathlib.Path,
        read_live: Callable[[], Awaitable[tuple[list[str], int | None]]],
        *,
        log: EventLog | None = None,
        event: str = "catalog_drift",
        log_sample: int = 50,
    ) -> Probe:
        """The watch body: `collect`, UNKNOWN when it raises (blind is never a clean bill), and on WARN
        the drifted names logged as `event` (a status store keeps the word only)."""
        try:
            out = await self.collect(migrations_dir, read_live)
        except Exception as exc:  # blind is fail, never a clean bill
            return Probe(Status.UNKNOWN, f"could not fingerprint the catalog ({type(exc).__name__}: {exc})", {})
        probe: Probe = out["probe"]
        if probe.status is Status.WARN and log is not None:
            log.warning(
                event,
                lines_live_only=out["live_only"][:log_sample],
                lines_snapshot_only=out["snapshot_only"][:log_sample],
                metrics=probe.metrics,
            )
        return probe
