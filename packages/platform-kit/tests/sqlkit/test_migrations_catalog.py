"""`sqlkit.migrations.catalog`: snapshot parsing, the allowlist, the diff, the verdict table, and the
probe's log line (the SQL listing runs against a real Postgres in test_migrations_pg.py)."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

import pytest

from platform_kit.sqlkit.migrations import catalog as cg
from platform_kit.watch.spec import PAGEABLE, Status

if TYPE_CHECKING:
    import pathlib

SNAP = (
    "# header\n# snapshot-max-migration: 20\n# snapshot: 2026-10-15\n"
    "table|app.a|r|p\ncolumn|app.a.id|integer|NOTNULL|-|\n"
)
CD = cg.CatalogDrift(
    "snap.txt", "allow.json", json.loads, regenerate_hint="rerun the replay", ledger_owner="the L watch"
)


def test_parse_snapshot_reads_the_stamp_and_skips_header_and_blank_lines() -> None:
    stamp, body = cg.parse_snapshot(SNAP + "\n\r\n")
    assert stamp == 20 and body == ["table|app.a|r|p", "column|app.a.id|integer|NOTNULL|-|"]
    assert cg.parse_snapshot("# no stamp\ntable|app.a|r|p\n")[0] is None
    assert cg.parse_snapshot(cg.stamp_line(7))[0] == 7


def test_the_allowlist_is_empty_when_absent_and_every_entry_needs_match_and_why(tmp_path: pathlib.Path) -> None:
    assert cg.load_allow(tmp_path / "missing.json", json.loads) == []
    p = tmp_path / "allow.json"
    p.write_text(
        json.dumps({"allow": [{"match": r"^hypertable\|app\.x\|", "why": " applied by hand "}]}), encoding="utf-8"
    )
    (r,) = cg.load_allow(p, json.loads)
    assert r.match.search("hypertable|app.x|1|ts|1 day") and r.why == "applied by hand"
    assert cg.allow_rules([{"match": "^t", "why": "w"}])[0].why == "w"  # a bare list reads too
    p.write_text(json.dumps({"allow": [{"match": "^table"}]}), encoding="utf-8")
    with pytest.raises(ValueError, match=r"allow\.json entry 0: needs `match` and a non-empty `why`"):
        cg.load_allow(p, json.loads)
    with pytest.raises(re.error):
        cg.allow_rules([{"match": "(", "why": "w"}])


def test_compare_names_both_directions_and_moves_matched_lines_to_allowed() -> None:
    rules = [cg.AllowRule(re.compile(r"^index\|app\.hand"), "known")]
    d = cg.compare(
        live=["table|app.a|r|p", "index|app.hand_idx|CREATE INDEX", "column|app.a.x|text|NULLABLE|-|"],
        snapshot=["table|app.a|r|p", "column|app.a.y|text|NULLABLE|-|"],
        rules=rules,
    )
    assert d.live_only == ["column|app.a.x|text|NULLABLE|-|"] and d.snapshot_only == ["column|app.a.y|text|NULLABLE|-|"]
    assert d.allowed == [("index|app.hand_idx|CREATE INDEX", "known")] and not d.clean
    assert cg.compare(["x"], ["x"], []).clean


_CLEAN = cg.Drift([], [])
_DRIFT = cg.Drift(["table|app.hand|r|p", "x|y"], ["z|w"])
_ALLOWED = cg.Drift([], [], [("h|q", "why")])


@pytest.mark.parametrize(
    ("drift", "kw", "status", "detail"),
    [
        (None, {"stamp": None, "reason": "snap not readable"}, Status.INSUFFICIENT, "snap not readable"),
        (None, {"stamp": None}, Status.INSUFFICIENT, "snap.txt carries no snapshot-max-migration stamp"),
        (
            _CLEAN,
            {"stamp": 19, "bundled": 20},
            Status.INSUFFICIENT,
            "snapshot stale: image bundles migration 20, snap.txt was taken at 19 — rerun the replay",
        ),
        (
            _CLEAN,
            {"live_max": 19},
            Status.INSUFFICIENT,
            "live ledger max 19 != snapshot stamp 20: the migrator has not run (the L watch owns that page); "
            "not comparing a half-applied catalog",
        ),
        (
            _DRIFT,
            {},
            Status.WARN,
            "catalog drift at 20: 2 live-only, 1 snapshot-only, 0 allowlisted — +table|app.hand|r|p; +x|y; -z|w",
        ),
        (_ALLOWED, {}, Status.OK, "live catalog == replay snapshot at 20 (1200 objects, 1 allowlisted)"),
        (_CLEAN, {}, Status.OK, "live catalog == replay snapshot at 20 (1200 objects)"),
    ],
)
def test_judge_verdict_table(drift, kw, status, detail) -> None:
    base: dict[str, Any] = {"stamp": 20, "bundled": 20, "live_max": 20, "n_live": 1200, "n_snapshot": 1200, **kw}
    p = CD.judge(drift, **base)
    assert (p.status, p.detail) == (status, detail)
    assert p.metrics["stamp"] == base["stamp"] and p.metrics["bundled_max"] == base["bundled"]
    if status in (Status.OK, Status.WARN):
        assert {"live_only", "snapshot_only", "allowed"} <= p.metrics.keys()
    assert Status.WARN not in PAGEABLE  # drift is a discipline breach, never a page


def test_judge_refuses_to_pass_a_stamped_snapshot_without_a_drift() -> None:
    with pytest.raises(ValueError, match="needs a Drift"):
        CD.judge(None, stamp=20, bundled=20, live_max=20, n_live=0, n_snapshot=0)


def test_the_defaults_name_no_consumer() -> None:
    p = cg.CatalogDrift("s", "a", json.loads).judge(_CLEAN, stamp=2, bundled=3, live_max=2, n_live=0, n_snapshot=0)
    assert p.detail.endswith("— regenerate it from a fresh replay")


class _Log:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    def warning(self, event: str, /, **kw: Any) -> None:
        self.events.append((event, kw))

    def error(self, event: str, /, **kw: Any) -> None:  # pragma: no cover - the protocol's other half
        self.events.append((event, kw))


async def test_the_probe_judges_logs_drift_by_name_and_is_unknown_when_blind(tmp_path: pathlib.Path) -> None:
    async def live() -> tuple[list[str], int | None]:
        return ["table|app.a|r|p", "table|app.hand|r|p"], 20

    async def broken() -> tuple[list[str], int | None]:
        raise RuntimeError("down")

    log = _Log()
    p = await CD.probe(tmp_path, live, log=log, event="drift_seen")
    assert p.status is Status.INSUFFICIENT and p.detail.endswith(
        "snap.txt not readable — the image carries no snapshot"
    )
    (tmp_path / "020_a.sql").write_text("", encoding="utf-8")
    (tmp_path / "snap.txt").write_text(SNAP, encoding="utf-8")
    p = await CD.probe(tmp_path, live, log=log, event="drift_seen", log_sample=1)
    assert p.status is Status.WARN and "+table|app.hand|r|p" in p.detail and "-column|app.a.id" in p.detail
    ((event, kw),) = log.events
    assert (
        event == "drift_seen"
        and kw["lines_live_only"] == ["table|app.hand|r|p"]
        and len(kw["lines_snapshot_only"]) == 1
    )
    (tmp_path / "allow.json").write_text(json.dumps([{"match": "^table|^column", "why": "fixture"}]), encoding="utf-8")
    assert (await CD.probe(tmp_path, live)).status is Status.OK
    p = await CD.probe(tmp_path, broken)
    assert p.status is Status.UNKNOWN and p.detail == "could not fingerprint the catalog (RuntimeError: down)"
