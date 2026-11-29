"""The conformance kit: what a DOMAIN's CI runs over ITS registry.

A domain loads its `content.yaml` through `registry.loader.load(...)` -- boot already refused every
schema defect -- and hands the result here with the directory of its recorded raw input. This
checks what a boot cannot, offline (no network, no DB):

  * every live source can be called STALE by something outside it: a `freshness` probe, a
    `heartbeat`, or a `watched_by` (a lane with no probe is never stale, so its silence would
    read as health);
  * every live source has recorded input under `<fixtures>/<id>/*.json`, each file marked
    SYNTHETIC (no scraped or licensed text is committed), and its kind's OFFLINE
    normalizer turns every record into a `ContentItem` that names its source, carries the source's
    rights, and has an id, a body and an `as_of`;
  * no fixture directory names a source the registry does not declare.

`conformance(...)` returns every finding (one line each, never the first and a rerun);
`assert_conformant(...)` raises them all. The consumer-side run IS the contract test: the library
never sees a domain's registry, so only the domain's CI can prove its sources conform.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from content_data.registry.loader import Loaded


def _record_findings(entry: Any, kind: Any, f: Path, raw: Any) -> list[str]:
    dc = entry.spec_fields()["data_class"]
    try:
        item = kind.normalize(raw, source_id=entry.id, data_class=dc)
    except Exception as exc:  # a normalizer that raises on its own fixture is the finding
        return [f"{entry.id}: {f.name}: normalize raised {type(exc).__name__}: {exc}"]
    out = []
    if tuple(item.uses) != (entry.id,):
        out.append(f"{entry.id}: {f.name}: an item must name its source (uses={item.uses!r})")
    if item.data_class != dc:
        out.append(f"{entry.id}: {f.name}: an item must carry its source's rights")
    if not (item.id and item.body and item.as_of is not None):
        out.append(f"{entry.id}: {f.name}: an item needs an id, a body and an as_of")
    return out


def _fixture_findings(entry: Any, kind: Any, fixtures: Path) -> list[str]:
    files = sorted((fixtures / entry.id).glob("*.json"))
    if not files:
        return [f"{entry.id}: no recorded raw input under {fixtures.name}/{entry.id}/ -- add one"]
    out: list[str] = []
    n = 0
    for f in files:
        text = f.read_text(encoding="utf-8")
        if "SYNTHETIC" not in text:
            out.append(f"{entry.id}: {f.name}: a fixture must be SYNTHETIC (no real content is committed)")
        records = json.loads(text)
        if not isinstance(records, list):
            out.append(f"{entry.id}: {f.name}: a fixture is a JSON list of raw records")
            continue
        for raw in records:
            out.extend(_record_findings(entry, kind, f, raw))
            n += 1
    if not n:
        out.append(f"{entry.id}: the fixture files hold no records")
    return out


def conformance(loaded: Loaded, fixtures: Path) -> list[str]:
    """Every finding for `loaded` (a domain's registry) against its recorded input in `fixtures`."""
    out: list[str] = []
    live = [e for e in loaded.entries if not e.retired]
    for e in live:
        if e.freshness is None and e.heartbeat is None and not e.watched_by:
            out.append(f"{e.id}: no freshness probe, heartbeat or watched_by -- nothing outside it can call it stale")
        kind = loaded.plugins.kinds[e.kind]
        if kind.normalize is None:
            out.append(f"{e.id}: kind {e.kind!r} registered no offline normalizer")
            continue
        out.extend(_fixture_findings(e, kind, fixtures))
    dirs = {p.name for p in fixtures.iterdir() if p.is_dir()} if fixtures.is_dir() else set()
    out.extend(
        f"{d}: a fixture directory for a source the registry does not declare"
        for d in sorted(dirs - {e.id for e in live})
    )
    return out


def assert_conformant(loaded: Loaded, fixtures: Path) -> None:
    """Raise AssertionError naming EVERY finding, or return."""
    if found := conformance(loaded, fixtures):
        raise AssertionError(f"{len(found)} conformance finding(s):\n" + "\n".join(f"  {x}" for x in found))


__all__ = ["assert_conformant", "conformance"]
