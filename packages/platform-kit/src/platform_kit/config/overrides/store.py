"""The SQL of the override ledger, the config versions and an on/off switch table (extras `[config]` + `[sql]`).

Every table is the CONSUMER'S: names come in validated (they are interpolated -- a bind cannot name
a table). The DDL is the consumer's migration; `ledger_ddl(spec)` and `versions_ddl(table)` return
the shapes these stores expect, for a consumer's migration or a test. Postgres only (`DISTINCT ON`,
`jsonb`, `set_config`, `pg_trigger`); the tests run every statement against a real Postgres.

  OverrideLedgerStore   attribute a write (who/why, transaction-local), list the ledger, and audit
                        it against the tables it shadows (`ledger.judge` reads `triggers`,
                        `diverged`, `unattributed`).
  ConfigVersionStore    what a `config_fp` MEANS (`record` in the stamped row's transaction,
                        `resolve`) and one graded table's stamping health (`audit`, read by
                        `graded.judge_unstamped`).
  FlagStore             a table of named on/off switches (flag, enabled, note, updated_at).

The caller owns the transaction: nothing here commits.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from sqlalchemy import text

from platform_kit.sqlkit import identifier, qualified

from .ledger import UNATTRIBUTED_PREFIX, LedgerSpec, OverrideActor


class _Sql:
    def __init__(self, session: Any) -> None:
        self._s = session

    async def _rows(self, sql: str, **params: Any) -> list[dict[str, Any]]:
        res = await self._s.execute(text(sql), params)
        return [dict(r) for r in res.mappings()]

    async def _first(self, sql: str, **params: Any) -> dict[str, Any] | None:
        rows = await self._rows(sql, **params)
        return rows[0] if rows else None

    async def _exec(self, sql: str, **params: Any) -> None:
        await self._s.execute(text(sql), params)


# -- the override ledger ---------------------------------------------------------------------------


def ledger_ddl(spec: LedgerSpec) -> list[str]:
    """The ledger table (operational columns only, by CHECK), its append-only guard, the audit trigger
    function and one trigger per table -- one statement per item. The functions are named after the
    ledger (`<ledger>_audit`, `<ledger>_append_only`), so two ledgers in one schema never share one. A
    baseline (the values in force when the ledger began) and the grants are the consumer's."""
    led = spec.ledger
    name = led.split(".")[1]
    pairs = ", ".join(f"('{t}', '{c}')" for t, (_k, cols) in spec.tables.items() for c in cols)
    fn, guard = f"{led}_audit", f"{led}_append_only"
    out = [
        f"""
CREATE TABLE IF NOT EXISTS {led} (
    id      bigserial   PRIMARY KEY,
    domain  text        NOT NULL,
    knob    text        NOT NULL,
    value   jsonb       NULL,
    set_by  text        NOT NULL,
    reason  text        NOT NULL,
    set_at  timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT {name}_operational_only CHECK ((domain, substring(knob FROM '[^.]+$')) IN ({pairs}))
)""",
        f"CREATE INDEX IF NOT EXISTS {name}_knob_newest ON {led} (domain, knob, id DESC)",
        f"CREATE INDEX IF NOT EXISTS {name}_set_at ON {led} (set_at)",
        f"""
CREATE OR REPLACE FUNCTION {guard}() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '{led} is append-only (%): write a new row instead', TG_OP;
END $$""",
        f"DROP TRIGGER IF EXISTS {name}_append_only ON {led}",
        f"CREATE TRIGGER {name}_append_only BEFORE UPDATE OR DELETE ON {led} FOR EACH ROW EXECUTE FUNCTION {guard}()",
        f"DROP TRIGGER IF EXISTS {name}_no_truncate ON {led}",
        f"CREATE TRIGGER {name}_no_truncate BEFORE TRUNCATE ON {led} FOR EACH STATEMENT EXECUTE FUNCTION {guard}()",
        f"""
CREATE OR REPLACE FUNCTION {fn}() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    n   jsonb := CASE WHEN TG_OP = 'DELETE' THEN NULL ELSE to_jsonb(NEW) END;
    o   jsonb := CASE WHEN TG_OP = 'INSERT' THEN NULL ELSE to_jsonb(OLD) END;
    r   jsonb := coalesce(n, o);
    k   text;
    col text;
    i   int;
BEGIN
    SELECT string_agg(r ->> c, '.' ORDER BY ord) INTO k
      FROM unnest(string_to_array(TG_ARGV[0], ',')) WITH ORDINALITY AS u(c, ord);
    FOR i IN 1 .. TG_NARGS - 1 LOOP
        col := TG_ARGV[i];
        IF TG_OP = 'UPDATE' AND (n -> col) IS NOT DISTINCT FROM (o -> col) THEN
            CONTINUE;
        END IF;
        INSERT INTO {led} (domain, knob, value, set_by, reason)
        VALUES (TG_TABLE_SCHEMA || '.' || TG_TABLE_NAME, k || '.' || col, n -> col,
                coalesce(nullif(current_setting('{spec.set_by_setting}', true), ''),
                         '{UNATTRIBUTED_PREFIX}' || session_user),
                coalesce(nullif(current_setting('{spec.reason_setting}', true), ''), 'unattributed ' || lower(TG_OP)));
    END LOOP;
    RETURN NULL;
END $$""",
    ]
    for table, (keys, cols) in spec.tables.items():
        args = ", ".join(f"'{a}'" for a in (",".join(keys), *cols))
        out.append(f"DROP TRIGGER IF EXISTS {spec.trigger} ON {table}")
        out.append(
            f"CREATE TRIGGER {spec.trigger} AFTER INSERT OR UPDATE OR DELETE ON {table} "
            f"FOR EACH ROW EXECUTE FUNCTION {fn}({args})"
        )
    return out


def _live(spec: LedgerSpec) -> str:
    """Every live operational value as (domain, knob, value), keyed exactly as the trigger keys it."""
    branches = []
    for table, (keys, cols) in spec.tables.items():
        key = " || '.' || ".join(f"(to_jsonb(t.*) ->> '{k}')" for k in keys)
        values = ", ".join(f"('{c}')" for c in cols)
        branches.append(
            f"SELECT '{table}'::text AS domain, {key} || '.' || c.col AS knob, to_jsonb(t.*) -> c.col AS value\n"
            f"      FROM {table} t CROSS JOIN (VALUES {values}) c(col)"
        )
    return "\n    UNION ALL\n    ".join(branches)


class OverrideLedgerStore(_Sql):
    """The ledger's reads and the attribution write, over the tables `spec` names."""

    def __init__(self, session: Any, spec: LedgerSpec) -> None:
        super().__init__(session)
        self.spec: LedgerSpec = spec
        led = spec.ledger
        self._active = f"""
SELECT DISTINCT ON (domain, knob) id, domain, knob, value, set_by, reason, set_at
  FROM {led}
 ORDER BY domain, knob, id DESC"""
        self._recent = f"""
SELECT id, domain, knob, value, set_by, reason, set_at
  FROM {led}
 WHERE set_at >= now() - make_interval(hours => CAST(:hours AS integer))
 ORDER BY id DESC
 LIMIT :lim"""
        # A row = the ledger no longer says what is in force: a trigger was dropped/disabled, or a
        # write bypassed it. A deleted row's newest ledger value is SQL NULL, so those are excluded
        # on the ledger side, and a live row that comes back without a ledger row is caught.
        self._diverged = f"""
WITH latest AS (
    SELECT DISTINCT ON (domain, knob) domain, knob, value
      FROM {led} ORDER BY domain, knob, id DESC
), live AS (
    {_live(spec)}
)
SELECT coalesce(l.domain, x.domain) AS domain, coalesce(l.knob, x.knob) AS knob,
       l.value AS live, x.value AS ledger
  FROM live l
  FULL JOIN (SELECT * FROM latest WHERE value IS NOT NULL) x ON x.domain = l.domain AND x.knob = l.knob
 WHERE l.value IS DISTINCT FROM x.value
 ORDER BY 1, 2
 LIMIT 50"""
        base = "" if spec.baseline_actor is None else " AND set_by <> CAST(:baseline AS text)"
        self._between = f"""
SELECT domain, knob, value, set_by, reason, set_at
  FROM {led}
 WHERE set_at >= :since AND set_at < :until{base}
 ORDER BY id
 LIMIT 200"""
        self._unattributed = f"""
SELECT domain, knob, set_by, reason, set_at
  FROM {led}
 WHERE set_by LIKE :prefix
   AND set_at >= now() - make_interval(hours => CAST(:hours AS integer))
 ORDER BY id DESC
 LIMIT 20"""

    async def attribute(self, actor: OverrideActor) -> None:
        """Name who/why for every ledger row the triggers write in THIS transaction. Call it in the
        same transaction as the write, before it. Transaction-local: it lapses at COMMIT/ROLLBACK, so
        one write's actor never leaks into the next transaction on a pooled connection."""
        # the setting names are literals (validated `ns.name` in LedgerSpec), so the statement reads
        # exactly as a hand-written one would; only the actor's values are binds
        await self._exec(
            f"SELECT set_config('{self.spec.set_by_setting}', :b, true), "
            f"set_config('{self.spec.reason_setting}', :r, true)",
            b=actor.set_by,
            r=actor.reason,
        )

    async def active(self) -> list[dict[str, Any]]:
        """The newest row per (domain, knob): the value in force and who set it."""
        return await self._rows(self._active)

    async def recent(self, *, hours: int, limit: int = 200) -> list[dict[str, Any]]:
        """Every write in the last `hours`, newest first."""
        return await self._rows(self._recent, hours=hours, lim=limit)

    async def diverged(self) -> list[dict[str, Any]]:
        """Knobs whose table value differs from their newest ledger row (empty = the ledger holds)."""
        return await self._rows(self._diverged)

    async def triggers(self) -> list[dict[str, Any]]:
        """The audit triggers present: tbl, enabled (tgenabled; 'D' = disabled), args (escape-encoded)."""
        return await self._rows(
            """
SELECT n.nspname || '.' || c.relname AS tbl, t.tgenabled::text AS enabled,
       encode(t.tgargs, 'escape') AS args
  FROM pg_trigger t
  JOIN pg_class c ON c.oid = t.tgrelid
  JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE t.tgname = CAST(:trigger AS name) AND NOT t.tgisinternal""",
            trigger=self.spec.trigger,
        )

    async def between(self, *, since: Any, until: Any) -> list[dict[str, Any]]:
        """Every operational write in [since, until), oldest first, with who/why; the baseline is not a change."""
        extra = {} if self.spec.baseline_actor is None else {"baseline": self.spec.baseline_actor}
        return await self._rows(self._between, since=since, until=until, **extra)

    async def unattributed(self, *, hours: int) -> list[dict[str, Any]]:
        """Writes in the window that set no actor: hand SQL, or a code path that forgot `attribute`."""
        return await self._rows(self._unattributed, prefix=UNATTRIBUTED_PREFIX + "%", hours=hours)


# -- config versions and the graded tables' stamping health ----------------------------------------


def versions_ddl(table: str) -> list[str]:
    """The versions table: fingerprint -> the knob values it stands for, per stamp set (`domain`)."""
    t = qualified(table, "config versions table")
    return [
        f"""
CREATE TABLE IF NOT EXISTS {t} (
    fingerprint   text        NOT NULL,
    domain        text        NOT NULL,
    knobs         jsonb       NOT NULL,
    git_sha       text        NULL,
    first_seen_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (fingerprint, domain)
)"""
    ]


class ConfigVersionStore(_Sql):
    """`table` = the versions table; `graded` = {graded table: its time column}, the tables that carry
    `fp_column`. `domain` in the versions table is the stamp set: the graded table's name."""

    def __init__(self, session: Any, table: str, graded: Mapping[str, str], *, fp_column: str = "config_fp") -> None:
        super().__init__(session)
        self.table: str = qualified(table, "config versions table")
        fp = identifier(fp_column, "stamp column")
        self._audit: dict[str, str] = {}
        for g, ts in graded.items():
            qualified(g, "graded table")
            identifier(ts, f"{g} time column")
            # `stamp_since` = when this table's first fingerprint was recorded (the stamp shipped);
            # NULL rows before it are history (unknown), after it a writer forgot.
            self._audit[g] = f"""
WITH since AS (SELECT min(first_seen_at) AS t FROM {self.table} WHERE domain = CAST(:tbl AS text)),
r AS (
    SELECT d.{ts} AS t, d.{fp} AS fp FROM {g} d
     WHERE d.{ts} >= now() - make_interval(hours => CAST(:hours AS integer))
)
SELECT (SELECT t FROM since) AS stamp_since,
       count(*) AS rows,
       count(*) FILTER (WHERE r.fp IS NULL
                          AND (SELECT t FROM since) IS NOT NULL
                          AND r.t >= (SELECT t FROM since)) AS unstamped_after,
       count(*) FILTER (WHERE r.fp IS NOT NULL AND NOT EXISTS (
           SELECT 1 FROM {self.table} v WHERE v.fingerprint = r.fp AND v.domain = CAST(:tbl AS text)
       )) AS unresolved,
       count(DISTINCT r.fp) AS fingerprints,
       count(*) FILTER (WHERE r.fp IS NULL AND r.t >= now() - interval '1 hour') AS unstamped_recent
FROM r"""

    async def record(self, *, fp: str, set_name: str, values: dict[str, Any], git_sha: str | None) -> None:
        """Insert the fingerprint's meaning once (idempotent on (fingerprint, domain))."""
        await self._exec(
            f"""
INSERT INTO {self.table} (fingerprint, domain, knobs, git_sha)
VALUES (:fp, :set_name, CAST(:values AS jsonb), :git_sha)
ON CONFLICT (fingerprint, domain) DO NOTHING""",
            fp=fp,
            set_name=set_name,
            values=json.dumps(values, sort_keys=True),
            git_sha=git_sha,
        )

    async def resolve(self, fp: str, set_name: str) -> dict[str, Any] | None:
        """The values a fingerprint stands for, or None when it is not recorded."""
        row = await self._first(
            f"SELECT knobs FROM {self.table} WHERE fingerprint = :fp AND domain = :d", fp=fp, d=set_name
        )
        return row["knobs"] if row else None

    async def audit(self, table: str, *, hours: int) -> dict[str, Any]:
        """Stamping health of one graded table over the last `hours`: stamp_since, rows,
        unstamped_after, unresolved, fingerprints, unstamped_recent."""
        sql = self._audit.get(table)
        if sql is None:
            raise KeyError(f"{table} is not a stamped graded table")
        return await self._first(sql, tbl=table, hours=hours) or {}


# -- named on/off switches -------------------------------------------------------------------------


def flags_ddl(table: str) -> list[str]:
    """A switch table: one row per flag."""
    t = qualified(table, "flag table")
    return [
        f"""
CREATE TABLE IF NOT EXISTS {t} (
    flag       text        PRIMARY KEY,
    enabled    boolean     NOT NULL,
    note       text        NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
)"""
    ]


class FlagStore(_Sql):
    """Named on/off switches the operator flips while the system runs (`table` = the switch table)."""

    def __init__(self, session: Any, table: str) -> None:
        super().__init__(session)
        self.table: str = qualified(table, "flag table")

    async def enabled(self, flag: str, *, default: bool = True) -> bool:
        """Current state of `flag`; `default` when the row is missing."""
        row = await self._first(f"SELECT enabled FROM {self.table} WHERE flag = :f", f=flag)
        return bool(row["enabled"]) if row is not None and row["enabled"] is not None else default

    async def set(self, flag: str, enabled: bool, *, note: str | None = None) -> None:
        """Toggle a flag (upsert; keeps the existing note when none given)."""
        await self._exec(
            f"""
INSERT INTO {self.table} (flag, enabled, note, updated_at)
VALUES (:f, :en, :note, now())
ON CONFLICT (flag) DO UPDATE SET
    enabled = EXCLUDED.enabled, updated_at = now(),
    note = COALESCE(EXCLUDED.note, {self.table}.note)""",
            f=flag,
            en=enabled,
            note=note,
        )

    async def row(self, flag: str) -> dict[str, Any] | None:
        """The whole row, or None when the flag was never set. `enabled()` collapses a missing row
        into its default, right for a kill-switch and wrong for a REQUEST flag: "nobody ever asked"
        and "asked, then served" are the same boolean but different facts; `updated_at` tells them apart."""
        return await self._first(f"SELECT flag, enabled, note, updated_at FROM {self.table} WHERE flag = :f", f=flag)

    async def all(self) -> list[dict[str, Any]]:
        """Every flag, by name; `updated_at` as text."""
        return await self._rows(f"SELECT flag, enabled, note, updated_at::text FROM {self.table} ORDER BY flag")


__all__ = [
    "ConfigVersionStore",
    "FlagStore",
    "OverrideLedgerStore",
    "flags_ddl",
    "ledger_ddl",
    "versions_ddl",
]
