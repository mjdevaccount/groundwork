"""`sqlkit.migrations.rollback`: the block parser, each refusal for its own reason, the accepted shape,
and `run`'s three outcomes over a recording store (the real statements run in test_migrations_pg.py)."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

import pytest

from platform_kit.sqlkit.migrations import rollback as rb

if TYPE_CHECKING:
    import pathlib

BLOCK = (
    "-- ROLLBACK-BEGIN\n-- DROP TABLE IF EXISTS app.probe;\n"
    "-- ALTER TABLE app.ledger DROP COLUMN IF EXISTS c;\n-- ROLLBACK-END"
)
GOOD = f"-- 900_probe\n{BLOCK}\nCREATE TABLE IF NOT EXISTS app.probe (id int);\n"


@pytest.fixture
def mig_dir(tmp_path: pathlib.Path) -> pathlib.Path:
    (tmp_path / "900_probe.sql").write_text(GOOD, encoding="utf-8")
    (tmp_path / "901_irreversible.sql").write_text(
        GOOD.replace(BLOCK, "-- ROLLBACK: irreversible — drops rows nothing re-creates"), encoding="utf-8"
    )
    (tmp_path / "902_prose.sql").write_text(
        GOOD.replace(BLOCK, "-- ROLLBACK-BEGIN\n-- just drop the thing by hand\n-- ROLLBACK-END"), encoding="utf-8"
    )
    (tmp_path / "903_empty.sql").write_text("-- ROLLBACK-BEGIN\n--\n-- ROLLBACK-END\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("not a migration", encoding="utf-8")
    return tmp_path


def _prose(stmt: str) -> str | None:
    return None if stmt.split(maxsplit=1)[0].upper() in {"DROP", "ALTER"} else f"not SQL: {stmt!r}"


def test_the_parser_reads_the_block_and_names_a_bad_line() -> None:
    assert rb.rollback_statements(["SELECT 1;"]) == (False, [], [])
    assert rb.rollback_statements([rb.BEGIN, "-- DROP x;"]) == (
        True,
        [],
        ["`-- ROLLBACK-BEGIN` without `-- ROLLBACK-END`"],
    )
    found, stmts, errs = rb.rollback_statements([rb.BEGIN, "-- DROP a;", "--", "DROP b;", rb.END])
    assert found and stmts == ["DROP a"] and errs == ["rollback line 3 not prefixed `-- `: 'DROP b;'"]


def test_the_good_file_is_accepted_with_its_statements_and_the_sha_of_its_bytes(mig_dir) -> None:
    r = rb.Rollback(mig_dir, "5s", check=_prose)
    d = r.decide(900, 900)
    assert d.ok and d.path is not None and d.path.name == "900_probe.sql"
    assert d.statements == ("DROP TABLE IF EXISTS app.probe", "ALTER TABLE app.ledger DROP COLUMN IF EXISTS c")
    assert d.sha256 == hashlib.sha256((mig_dir / "900_probe.sql").read_bytes()).hexdigest()
    plan = r.plan_text(d, table="app.ledger", events_table="app.ledger_events")
    assert plan.splitlines() == [
        "ROLLBACK PLAN for 900_probe.sql (one transaction, lock_timeout 5s):",
        "  DROP TABLE IF EXISTS app.probe;",
        "  ALTER TABLE app.ledger DROP COLUMN IF EXISTS c;",
        "  DELETE FROM app.ledger WHERE version = 900;",
        "  INSERT INTO app.ledger_events (version, event, sha256, applied_by) "
        f"VALUES (900, 'rollback', '{d.sha256[:12]}…', current_user);",
    ]


@pytest.mark.parametrize(
    ("version", "live_max", "needle"),
    [
        (
            899,
            900,
            "refused: version 899 is not the live max 900 (below it) — only the newest applied migration rolls back",
        ),
        (901, 900, "not the live max 900 (above it)"),
        (904, 904, "refused: no 904_*.sql in "),
        (
            901,
            901,
            "refused: 901_irreversible.sql has no executable rollback block (`-- ROLLBACK: irreversible` or "
            "pre-contract prose cannot be run)",
        ),
        (902, 902, "refused: 902_prose.sql's rollback block is not runnable: not SQL: 'just drop the thing by hand'"),
        (903, 903, "refused: 903_empty.sql's rollback block is not runnable: empty block"),
    ],
)
def test_each_refusal_names_its_own_reason(mig_dir, version, live_max, needle) -> None:
    d = rb.Rollback(mig_dir, "5s", check=_prose).decide(version, live_max)
    assert not d.ok and d.refusal is not None and needle in d.refusal, d.refusal
    assert d.statements == ()


def test_without_a_check_any_statement_is_accepted(mig_dir) -> None:
    assert rb.Rollback(mig_dir, "5s").decide(902, 902).statements == ("just drop the thing by hand",)


def test_the_box_guard_reads_a_path(tmp_path: pathlib.Path) -> None:
    assert rb.DEFAULT_BOX_MARKER.as_posix() == "/.dockerenv"
    why = rb.box_refusal(tmp_path / "absent", "Run it there: x")
    where = (tmp_path / "absent").as_posix()
    assert why == f"refused: not in a container on the box ({where} does not exist). Run it there: x"
    assert rb.box_refusal(tmp_path / "absent") == why.removesuffix(" Run it there: x")
    marker = tmp_path / "present"
    marker.write_text("", encoding="utf-8")
    assert rb.box_refusal(marker) is None


class _Store:
    table = "app.ledger"
    events_table = "app.ledger_events"

    def __init__(self, live_max: int, fail_at: str | None = None) -> None:
        self._max, self._fail = live_max, fail_at
        self.calls: list[tuple[object, ...]] = []

    async def live_max(self) -> int:
        return self._max

    async def execute_ddl(self, statements: list[str], lock_timeout: str) -> None:
        self.calls.append(("ddl", tuple(statements), lock_timeout))
        if self._fail == "ddl":
            raise RuntimeError("boom")

    async def delete_row(self, version: int) -> int:
        self.calls.append(("delete", version))
        return 1

    async def insert_event(self, version: int, event: str, sha256: str | None) -> None:
        self.calls.append(("event", version, event, sha256 is not None))


class _Session:
    def __init__(self) -> None:
        self.ended: list[str] = []

    async def commit(self) -> None:
        self.ended.append("commit")

    async def rollback(self) -> None:
        self.ended.append("rollback")


async def test_run_refuses_plans_executes_and_rolls_back(mig_dir) -> None:
    r = rb.Rollback(mig_dir, "5s", check=_prose, finished="next deploy re-applies it")
    lines: list[str] = []

    s, st = _Session(), _Store(900)
    assert await r.run(s, st, 899, plan=False, out=lines.append) == rb.EXIT_REFUSED
    assert st.calls == [] and s.ended == [] and "not the live max" in lines[-1]

    assert await r.run(s, st, 900, plan=True, out=lines.append) == rb.EXIT_DONE
    assert st.calls == [] and lines[-1] == "plan only — nothing executed"

    assert await r.run(s, st, 900, plan=False, out=lines.append) == rb.EXIT_DONE
    assert [c[0] for c in st.calls] == ["ddl", "delete", "event"] and s.ended == ["commit"]
    assert st.calls[0][2] == "5s" and st.calls[2] == ("event", 900, "rollback", True)
    assert lines[-1] == (
        "rolled back 900_probe.sql: 2 statement(s), ledger row deleted (1), `rollback` event "
        "written. next deploy re-applies it"
    )

    s, st = _Session(), _Store(900, fail_at="ddl")
    assert await r.run(s, st, 900, plan=False, out=lines.append) == rb.EXIT_FAILED
    assert s.ended == ["rollback"] and [c[0] for c in st.calls] == ["ddl"]
    assert lines[-1] == "FAILED, transaction rolled back, ledger untouched: RuntimeError: boom"
