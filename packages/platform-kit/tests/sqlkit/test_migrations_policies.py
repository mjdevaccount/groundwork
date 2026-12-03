"""`sqlkit.migrations.policies`: the migrations are the declaration, replayed IN ORDER.

THE TEST THAT MATTERS MOST is `test_a_later_remove_outvotes_an_earlier_add`. A tree that removed
retention on purpose looks, by count, exactly like a tree that lost it; a detector that counted, or
diffed against a hand-kept list, would demand the policy back and delete the history it kept.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from platform_kit.sqlkit.migrations.policies import compare, declared_policies, judge, probe
from platform_kit.watch.spec import Status

if TYPE_CHECKING:
    import pathlib


def _write(d: pathlib.Path, name: str, body: str) -> None:
    (d / name).write_text(body, encoding="utf-8")


def test_a_later_remove_outvotes_an_earlier_add(tmp_path: pathlib.Path) -> None:
    _write(tmp_path, "228_add.sql", "SELECT add_retention_policy('app.ticks', interval '365 days');")
    _write(tmp_path, "230_remove.sql", "SELECT remove_retention_policy('app.ticks', if_exists => TRUE);")
    assert declared_policies(tmp_path)["retention"] == set()


def test_ordering_is_numeric_and_a_file_the_migrator_skips_declares_nothing(tmp_path: pathlib.Path) -> None:
    _write(tmp_path, "099_add.sql", "SELECT add_retention_policy('app.t', interval '1 d');")
    _write(tmp_path, "105_remove.sql", "SELECT remove_retention_policy('app.t');")
    _write(tmp_path, "notes.sql", "SELECT add_retention_policy('app.u', interval '1 d');")
    assert declared_policies(tmp_path)["retention"] == set()


def test_comments_columnstore_and_drops(tmp_path: pathlib.Path) -> None:
    _write(tmp_path, "001_a.sql",
           "SELECT add_compression_policy('app.a', interval '7 d');\n"
           "SELECT add_columnstore_policy('app.b', after => interval '7 d');\n"
           "SELECT add_retention_policy('app.c', interval '7 d');\n"
           "SELECT add_retention_policy('app.d', interval '7 d');\n"
           "-- DOWN: SELECT remove_compression_policy('app.a');\n")  # fmt: skip
    _write(tmp_path, "002_drop.sql", 'DROP TABLE IF EXISTS app.c, "app.d" CASCADE;\n-- DROP TABLE app.b;\n')
    assert declared_policies(tmp_path) == {"retention": set(), "compression": {"app.a", "app.b"}}


def test_a_drop_before_a_recreate_does_not_outvote_the_later_add(tmp_path: pathlib.Path) -> None:
    _write(tmp_path, "001_drop.sql", "DROP TABLE app.t;")
    _write(tmp_path, "002_add.sql", "SELECT add_retention_policy('app.t', interval '1 d');")
    assert declared_policies(tmp_path)["retention"] == {"app.t"}


def test_a_missing_directory_is_empty_not_an_error(tmp_path: pathlib.Path) -> None:
    assert declared_policies(tmp_path / "absent") == {"retention": set(), "compression": set()}


def test_an_unreadable_migration_is_skipped_not_raised(tmp_path: pathlib.Path) -> None:
    (tmp_path / "001_odd.sql").mkdir()  # a name the rule matches that cannot be read as a file
    _write(tmp_path, "002_add.sql", "SELECT add_retention_policy('app.t', interval '1 d');")
    assert declared_policies(tmp_path)["retention"] == {"app.t"}


DECL = {"retention": {"app.a"}, "compression": {"app.b"}}


def test_the_three_states_and_their_verdicts() -> None:
    ok = compare(DECL, {"retention": {"app.a"}, "compression": {"app.b"}}, {"app.a", "app.b"})
    assert judge(ok).status is Status.OK
    assert judge(ok).detail == "1 retention + 1 compression policies match the migrations"

    missing = compare(DECL, {"retention": set(), "compression": {"app.b"}}, {"app.a", "app.b"})
    assert missing["missing"] == {"retention": ["app.a"]}
    assert (judge(missing).status, judge(missing).detail) == (
        Status.WARN,
        "declared by a migration but ABSENT from the catalog — the ledger says applied, so the migrator "
        "will never re-run it: retention: app.a",
    )

    extra = compare(DECL, {"retention": {"app.a", "app.x"}, "compression": {"app.b"}}, {"app.a", "app.b", "app.x"})
    assert (judge(extra).status, judge(extra).detail) == (
        Status.WARN,
        "running but declared by NO migration — a policy nobody wrote down: retention: app.x",
    )

    stale = compare(DECL, {"retention": set(), "compression": {"app.b"}}, {"app.b"})
    assert stale["stale_declaration"] == {"retention": ["app.a"]} and not stale["missing"]
    assert (judge(stale).status, judge(stale).detail) == (
        Status.INSUFFICIENT,
        "declared on a table that no longer exists under that name (a rename or a drop left the "
        "migration dangling): retention: app.a",
    )


def test_without_a_hypertable_list_it_over_reports_rather_than_under() -> None:
    out = compare(DECL, {"retention": set(), "compression": set()})
    assert out["missing"] == {"retention": ["app.a"], "compression": ["app.b"]} and not out["stale_declaration"]


async def test_the_probe_is_insufficient_without_a_tree_and_unknown_when_blind(tmp_path: pathlib.Path) -> None:
    async def live() -> dict[str, set[str]]:
        return {"retention": {"app.a"}, "compression": set()}

    async def tables() -> set[str]:
        return {"app.a"}

    async def broken() -> set[str]:
        raise RuntimeError("no extension")

    p = await probe(tmp_path / "absent", live, tables)
    assert p.status is Status.INSUFFICIENT and "cannot compare declared policies against the catalog" in p.detail
    _write(tmp_path, "001_a.sql", "SELECT add_retention_policy('app.a', interval '1 d');")
    assert (await probe(tmp_path, live, tables)).status is Status.OK
    p = await probe(tmp_path, live, broken)
    assert p.status is Status.UNKNOWN and p.detail == "could not read policy state (RuntimeError: no extension)"


class _Result:
    def __init__(self, rows: list[tuple[str, ...]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[str, ...]]:
        return self._rows


class _Session:
    """Stands in for the session only to prove the row-to-kind mapping; the statements need the
    extension and run in the consumer's replay test."""

    def __init__(self, rows: list[tuple[str, ...]]) -> None:
        self.rows = rows
        self.binds: list[dict[str, object] | None] = []

    async def execute(self, stmt: object, binds: dict[str, object] | None = None) -> _Result:
        self.binds.append(binds)
        return _Result(self.rows)


async def test_the_running_policy_read_maps_procedures_to_kinds() -> None:
    from platform_kit.sqlkit.migrations.catalog_store import hypertables, live_policies

    s = _Session([("policy_retention", "app.a"), ("policy_compression", "app.b"), ("policy_other", "app.c")])
    assert await live_policies(s) == {"retention": {"app.a"}, "compression": {"app.b"}}
    assert s.binds == [{"procs": ["policy_compression", "policy_retention"]}]
    assert await hypertables(_Session([("app.a",), ("app.b",)])) == {"app.a", "app.b"}
