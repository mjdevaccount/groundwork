"""The run-ledger and model-registry contracts, as checks any backend's suite runs.

A backend that passes them can stand in for the standard-library stores (`stores`, `registry`)
without a caller noticing. Each check writes under fresh random kinds and names, so it runs against
a shared or long-lived store. A broken-storage check takes a backend whose storage is gone and
holds that the failure is reported, never raised and never read as "empty".

`test_store_contract.py` runs them against this package's own stores (the reference) and shows each
can fire; the MLflow suite runs them against a tracking server and a SQLite store. The same
contracts as llm-ports' `testing.conformance` learning checks, where they were first written.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from learn_kit import VERDICT_KEY, Clause, Verdict

if TYPE_CHECKING:
    from learn_kit._protocols import ModelRegistry, RunLedger
    from learn_kit._types import Decision


def _tag() -> str:
    return uuid.uuid4().hex[:12]


def _verdict(decision: Decision) -> dict[str, Any]:
    clauses = () if decision == "could_not_run" else (Clause("n", decision == "pass", 10, 5, ">="),)
    return Verdict("contract", "", decision, clauses, reason=decision).as_dict()


async def check_run_ledger(ledger: RunLedger) -> None:
    """A working ledger: empty reads, round trip, newest wins, the three filters, never raises."""
    kind, other = f"contract-{_tag()}", f"contract-{_tag()}"
    subject = 'it\'s "quoted"'  # a query-backed ledger must not splice a subject into its query
    params: dict[str, Any] = {"window": 20, "name": "w", "nested": {"a": [1, 2.5, None]}}
    metrics: dict[str, Any] = {"n": 12, "err": 0.25, "flag": True, "label": "x", VERDICT_KEY: _verdict("pass")}

    got = await ledger.latest(kind)
    assert got.ok and got.row is None, f"a kind never written read as {got}"
    wrote = await ledger.append(kind, subject=subject, params=params, metrics=metrics)
    assert wrote.ok and wrote.written == 1, f"append returned {wrote}"
    assert wrote.ref is None or (isinstance(wrote.ref, str) and wrote.ref), f"ref {wrote.ref!r}"

    got = await ledger.latest(kind, subject=subject)
    row = got.row
    assert got.ok and row is not None, f"the row just written read as {got}"
    assert (row.kind, row.subject) == (kind, subject)
    assert dict(row.params) == params and dict(row.metrics) == metrics
    assert row.at.tzinfo is not None
    assert wrote.ref is None or row.ref == wrote.ref

    for sub, seq, more in ((subject, 2, {VERDICT_KEY: _verdict("could_not_run")}), ("b", 3, {"n": 1})):
        assert (await ledger.append(kind, subject=sub, params={"seq": seq}, metrics=more)).ok
    newest = await ledger.latest(kind)
    assert newest.row is not None and newest.row.params == {"seq": 3}, f"newest read {newest}"
    mine = await ledger.latest(kind, subject=subject)
    assert mine.row is not None and mine.row.params == {"seq": 2}, f"subject read {mine}"

    decisive = await ledger.latest(kind, decisions=("pass", "fail"))
    assert decisive.row is not None and decisive.row.params == params, f"decision read {decisive}"
    none = await ledger.latest(kind, decisions=("insufficient",))
    assert none.ok and none.row is None, f"no insufficient row was written; read {none}"
    apart = await ledger.latest(other)
    assert apart.ok and apart.row is None, f"another kind read {apart}"

    odd = await ledger.append(other, subject="", params={}, metrics={"x": {1, 2}})
    assert odd.outcome in ("ok", "request_fault"), f"a set value answered {odd}"


async def check_unavailable_run_ledger(ledger: RunLedger) -> None:
    """A ledger whose storage is gone: the write fails loud, and a read is not empty."""
    wrote = await ledger.append("contract", subject="", params={}, metrics={})
    assert wrote.outcome == "unavailable" and wrote.written == 0 and wrote.reason, f"append returned {wrote}"
    got = await ledger.latest("contract")
    assert got.outcome == "unavailable" and got.row is None, f"latest returned {got}"


async def check_model_registry(registry: ModelRegistry) -> None:
    """A working registry: versions from 1, round trip, aliases move and need a version, never raises."""
    name, other = f"contract-{_tag()}", f"contract-{_tag()}"
    model: dict[str, Any] = {"w": [0.5, -1.0], "bias": 0.1, "label": "logit"}

    miss = await registry.by_alias(name, "champion")
    assert miss.ok and miss.version is None, f"an unknown model read as {miss}"
    miss = await registry.get(name, 1)
    assert miss.ok and miss.version is None, f"an unknown version read as {miss}"

    one = await registry.register(
        name, model=model, artifact_uri="s3://contract/m/1", run_ref="run-1", tags={"by": "contract"}
    )
    two = await registry.register(name, model={"w": [1.0]})
    assert (one.ref, two.ref) == ("1", "2") and one.ok and two.ok, f"got {one}, {two}"

    got = await registry.get(name, 1)
    mv = got.version
    assert got.ok and mv is not None, f"version 1 read as {got}"
    assert (mv.name, mv.version, dict(mv.model)) == (name, 1, model)
    assert (mv.artifact_uri, mv.run_ref) == ("s3://contract/m/1", "run-1")
    assert dict(mv.tags).get("by") == "contract" and mv.at.tzinfo is not None

    await registry.set_alias(name, "champion", 1)
    first = await registry.by_alias(name, "champion")
    moved = await registry.set_alias(name, "champion", 2)
    second = await registry.by_alias(name, "champion")
    assert first.version is not None and first.version.version == 1 and moved.ok
    assert second.version is not None and second.version.version == 2
    still = await registry.get(name, 1)
    assert still.version is not None and dict(still.version.model) == model, "a version changed"

    bad = await registry.set_alias(name, "champion", 99)
    assert bad.outcome == "request_fault", f"alias to a missing version returned {bad}"
    kept = await registry.by_alias(name, "champion")
    assert kept.version is not None and kept.version.version == 2, f"alias moved: {kept}"
    unset = await registry.by_alias(name, "challenger")
    assert unset.ok and unset.version is None, f"an unset alias read as {unset}"

    for bad_version in ("1", 1.0, True):  # `Written.ref` is "1": passing it back must not raise or match
        typed = await registry.get(name, bad_version)  # type: ignore[arg-type]  # a wrong type is the input under test
        assert typed.outcome == "request_fault", f"get({bad_version!r}) returned {typed}"
        aliased = await registry.set_alias(name, "champion", bad_version)  # type: ignore[arg-type]  # a wrong type is the input under test
        assert aliased.outcome == "request_fault", f"set_alias to {bad_version!r}: {aliased}"

    fresh = await registry.register(other, model={})
    assert fresh.ok and fresh.ref == "1", f"a new name's first version is {fresh}"
    odd = await registry.register(other, model={"x": {1, 2}})
    assert odd.outcome == "request_fault", f"a set value answered {odd}"
    mixed = await registry.register(other, model={1: "a", "b": 2})  # type: ignore[dict-item]  # JSON-able, not with sorted keys
    assert mixed.outcome == "request_fault", f"mixed key types answered {mixed}"


async def check_unavailable_model_registry(registry: ModelRegistry) -> None:
    """A registry whose storage is gone: the write fails loud, and no read is empty."""
    wrote = await registry.register("contract", model={})
    assert wrote.outcome == "unavailable" and wrote.written == 0, f"register returned {wrote}"
    for got in (await registry.by_alias("contract", "champion"), await registry.get("contract", 1)):
        assert got.outcome == "unavailable" and got.version is None, f"read returned {got}"
