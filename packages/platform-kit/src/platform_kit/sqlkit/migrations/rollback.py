"""The rollback runner: a migration's `-- ROLLBACK-BEGIN/END` block, executed, and the ledger moved.

WHY. A rollback block nothing runs is a hand-pasted psql session with no ledger effect: the row
stays, so a max-based migrator skips the version forever, and the ledger verdict cannot tell a
rollback from drift. `Rollback.run` executes the block AND moves the ledger in ONE transaction, and
refuses everything that would make that unsafe:

  version != live max     a gap below the live max is never applied again by a max-based migrator
  no executable block     `-- ROLLBACK: irreversible`, or prose, cannot be run
  off the target machine  a marker PATH (a container's `/.dockerenv`, say) does not exist; a path,
                          never a process probe, because a workstation can run a same-named container

THE BLOCK. Every inner line is a SQL comment (`-- ` prefixed, or a bare `--`), so the file applies
without it; statements split on `;`:

    -- ROLLBACK-BEGIN
    -- DROP TABLE IF EXISTS app.thing;
    -- ROLLBACK-END

`rollback_statements` is the one parser: a contract lint that accepts the block and the runner
that executes it must read it the same way. `check` (optional) is the caller's per-statement
parse check (a SQL parser it already depends on); None = any non-empty statement is accepted.

`decide` is PURE; `run` is the one transaction: SET LOCAL lock_timeout -> block -> DELETE ledger row
-> INSERT `rollback` event -> COMMIT. A failing statement rolls everything back: the row survives,
no event lands, the operator reads the error.
"""

from __future__ import annotations

import pathlib
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from platform_kit.sqlkit.migrations.files import NAME_PATTERN, file_for, file_sha256

BEGIN = "-- ROLLBACK-BEGIN"
END = "-- ROLLBACK-END"
EXIT_DONE, EXIT_FAILED, EXIT_REFUSED = 0, 1, 2
#: Docker writes this file into every container at start; a workstation has none.
DEFAULT_BOX_MARKER = pathlib.Path("/.dockerenv")


def rollback_statements(lines: list[str]) -> tuple[bool, list[str], list[str]]:
    """(block found, statements, line-shape errors) for the `-- ROLLBACK-BEGIN/END` block."""
    if BEGIN not in lines:
        return False, [], []
    start = lines.index(BEGIN) + 1
    if END not in lines[start:]:
        return True, [], [f"`{BEGIN}` without `{END}`"]
    inner = lines[start : lines.index(END, start)]
    errors = [
        f"rollback line {i + 1} not prefixed `-- `: {ln!r}"
        for i, ln in enumerate(inner)
        if not (ln == "--" or ln.startswith("-- "))
    ]
    body = "\n".join(ln[3:] for ln in inner if ln.startswith("-- "))
    stmts = [s.strip() for s in body.split(";") if s.strip()]
    return True, stmts, errors


def box_refusal(marker: pathlib.Path, run_hint: str = "") -> str | None:
    """None when `marker` exists (on the target machine), else the refusal, ending with `run_hint`
    (where and how to run it instead)."""
    if marker.exists():
        return None
    tail = f" {run_hint}" if run_hint else ""
    return f"refused: not in a container on the box ({marker.as_posix()} does not exist).{tail}"


@dataclass(frozen=True)
class Decision:
    version: int
    refusal: str | None = None
    path: pathlib.Path | None = None
    statements: tuple[str, ...] = field(default_factory=tuple)
    sha256: str | None = None

    @property
    def ok(self) -> bool:
        return self.refusal is None


class RollbackStore(Protocol):
    """What `run` needs from the ledger (`ledger_store.LedgerStore` is one)."""

    table: str
    events_table: str

    async def live_max(self) -> int: ...

    async def execute_ddl(self, statements: list[str], lock_timeout: str) -> None: ...

    async def delete_row(self, version: int) -> int: ...

    async def insert_event(self, version: int, event: str, sha256: str | None) -> None: ...


_DEFAULT_FINISHED = "the version now reads `pending`; the next migrate run re-applies it"


@dataclass(frozen=True)
class Rollback:
    """One tree's rollback policy. `lock_timeout` should be the migrator's own bound; `finished`
    is the sentence after a done rollback (what now reads differently, and who will say so)."""

    migrations_dir: pathlib.Path
    lock_timeout: str
    check: Callable[[str], str | None] | None = None
    finished: str = _DEFAULT_FINISHED
    pattern: re.Pattern[str] = NAME_PATTERN

    def decide(self, version: int, live_max: int) -> Decision:
        """PURE: the refusals, in order, then the statements the block holds."""
        if version != live_max:
            side = "below" if version < live_max else "above"
            return Decision(
                version,
                f"refused: version {version} is not the live max {live_max} "
                f"({side} it) — only the newest applied migration rolls back",
            )
        path = file_for(version, self.migrations_dir, pattern=self.pattern)
        if path is None:
            return Decision(
                version,
                f"refused: no {version:03d}_*.sql in {self.migrations_dir} — this image "
                "does not carry the file whose block would run",
            )
        found, stmts, errors = rollback_statements(path.read_text(encoding="utf-8").splitlines())
        if not found:
            return Decision(
                version,
                f"refused: {path.name} has no executable rollback block "
                "(`-- ROLLBACK: irreversible` or pre-contract prose cannot be run)",
                path,
            )
        bad = list(errors)
        if self.check is not None:
            bad += [e for s in stmts if (e := self.check(s))]
        if bad or not stmts:
            return Decision(
                version,
                f"refused: {path.name}'s rollback block is not runnable: " + ("; ".join(bad) or "empty block"),
                path,
            )
        return Decision(version, None, path, tuple(stmts), file_sha256(path))

    def plan_text(self, d: Decision, *, table: str, events_table: str) -> str:
        """What a `--plan` prints: the exact statements, then the two ledger writes."""
        head = (
            f"ROLLBACK PLAN for {d.path.name if d.path else d.version} "
            f"(one transaction, lock_timeout {self.lock_timeout}):"
        )
        body = [f"  {s};" for s in d.statements]
        body.append(f"  DELETE FROM {table} WHERE version = {d.version};")
        body.append(
            f"  INSERT INTO {events_table} (version, event, sha256, applied_by) "
            f"VALUES ({d.version}, 'rollback', '{(d.sha256 or '')[:12]}…', current_user);"
        )
        return "\n".join([head, *body])

    async def run(
        self,
        session: Any,
        store: RollbackStore,
        version: int,
        *,
        plan: bool,
        out: Callable[[str], None] = print,
    ) -> int:
        """A CLI's whole body after its machine guard. Returns the exit code (EXIT_DONE done or
        planned, EXIT_FAILED failed mid-block, EXIT_REFUSED refused). `session` commits or rolls back
        the one transaction `store` writes in."""
        d = self.decide(version, await store.live_max())
        if not d.ok:
            out(d.refusal or "refused")
            return EXIT_REFUSED
        out(self.plan_text(d, table=store.table, events_table=store.events_table))
        if plan:
            out("plan only — nothing executed")
            return EXIT_DONE
        try:
            await store.execute_ddl(list(d.statements), self.lock_timeout)
            deleted = await store.delete_row(version)
            await store.insert_event(version, "rollback", d.sha256)
            await session.commit()
        except Exception as exc:  # one transaction: nothing of the above persists
            await session.rollback()
            out(f"FAILED, transaction rolled back, ledger untouched: {type(exc).__name__}: {exc}")
            return EXIT_FAILED
        name = d.path.name if d.path else version
        out(
            f"rolled back {name}: {len(d.statements)} statement(s), ledger row deleted ({deleted}), "
            f"`rollback` event written. {self.finished}"
        )
        return EXIT_DONE
