# ruff: noqa: E501 -- the listing SQL keeps its lines whole
"""The catalog reads (extra `[sql]`): ONE deterministic listing of the objects a migration can change,
and the TimescaleDB policy / hypertable reads `policies` compares against.

THE LINE IS THE UNIT. Each row is `kind|fqn|detail`, sorted in Python (a SQL ORDER BY is
collation-dependent), so a diff between two databases NAMES the object that differs. What is left
OUT is what differs between a fresh replay and a long-lived database with no migration having
changed it (server version, owner, internal ids):

  table       relkind + persistence                       (no owner, tablespace, reloptions, oid)
  sequence    name only
  column      type, null-ness, default expression, identity/generated flags  (no attcompression)
  index       pg_get_indexdef, whitespace-collapsed
  constraint  pg_get_constraintdef, whitespace-collapsed (PG18's NOT NULL constraint rows excluded)
  view        md5 of the lower-cased, whitespace-collapsed pg_get_viewdef (a continuous aggregate is
              its `cagg` line instead: its definition names an internal, creation-order id)
  function    identity arguments, result type, prokind, md5 of the whitespace-collapsed body
  grant       aclexplode(relacl) per grantee, coarsened to R (SELECT/USAGE) and W (INSERT/UPDATE/
              DELETE/TRUNCATE); the owner's self-entry and grantors dropped (the owner differs between
              a container and a long-lived database)
  defacl      pg_default_acl per (scope schema, object type) per grantee, coarsened like `grant` plus
              X (EXECUTE); the defaulting role and its self-entry dropped
  hypertable  each dimension's column + interval                    (timescale=True)
  cagg        view name + materialized_only + source hypertable      (timescale=True)
  policy      proc_name + target (a cagg's mapped back to its view) + config minus the internal ids,
              no schedule_interval (an extension-version default)  (timescale=True)

Extension-owned objects (pg_depend deptype 'e') are excluded in every kind; objects outside the scope
schemas never appear. READ through `pg_catalog`, not `information_schema` (privilege-filtered).
SEARCH_PATH IS PINNED to pg_catalog for the transaction: the `pg_get_*def` and `format_type` printers
qualify a name only when it is not visible on the current path, so the same catalog prints
differently from two connections otherwise.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text

from platform_kit.sqlkit.migrations.policies import KIND_FOR_PROC, KINDS

_SCOPE = """
WITH scope AS (
    SELECT n.oid AS nspoid, n.nspname
      FROM pg_namespace n
     WHERE n.nspname = ANY(CAST(:schemas AS text[]))
), rels AS (
    SELECT c.oid, s.nspname, c.relname, c.relkind, c.relpersistence, c.relacl, c.relowner
      FROM pg_class c JOIN scope s ON s.nspoid = c.relnamespace
     WHERE c.relkind IN ('r', 'p', 'f', 'v', 'm', 'S')
       AND NOT EXISTS (SELECT 1 FROM pg_depend d
                        WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid
                          AND d.deptype = 'e')
)"""

_CAGGS = """, caggs AS (
    SELECT view_schema, view_name, materialized_only, hypertable_schema, hypertable_name,
           materialization_hypertable_schema, materialization_hypertable_name
      FROM timescaledb_information.continuous_aggregates
)"""

_BEFORE_VIEW = """
SELECT line FROM (
    SELECT 'table|' || nspname || '.' || relname || '|' || CAST(relkind AS text) || '|' || CAST(relpersistence AS text) AS line
      FROM rels WHERE relkind IN ('r', 'p', 'f')
    UNION ALL
    SELECT 'sequence|' || nspname || '.' || relname FROM rels WHERE relkind = 'S'
    UNION ALL
    SELECT 'column|' || r.nspname || '.' || r.relname || '.' || a.attname
           || '|' || format_type(a.atttypid, a.atttypmod)
           || '|' || CASE WHEN a.attnotnull THEN 'NOTNULL' ELSE 'NULLABLE' END
           || '|' || COALESCE(regexp_replace(pg_get_expr(ad.adbin, ad.adrelid), '\\s+', ' ', 'g'), '-')
           || '|' || CAST(a.attidentity AS text) || CAST(a.attgenerated AS text)
      FROM rels r
      JOIN pg_attribute a ON a.attrelid = r.oid AND a.attnum > 0 AND NOT a.attisdropped
      LEFT JOIN pg_attrdef ad ON ad.adrelid = a.attrelid AND ad.adnum = a.attnum
     WHERE r.relkind IN ('r', 'p', 'f', 'v', 'm')
    UNION ALL
    SELECT 'index|' || r.nspname || '.' || ic.relname
           || '|' || regexp_replace(pg_get_indexdef(i.indexrelid), '\\s+', ' ', 'g')
      FROM pg_index i JOIN rels r ON r.oid = i.indrelid JOIN pg_class ic ON ic.oid = i.indexrelid
    UNION ALL
    SELECT 'constraint|' || r.nspname || '.' || r.relname || '.' || con.conname
           || '|' || regexp_replace(pg_get_constraintdef(con.oid), '\\s+', ' ', 'g')
      FROM pg_constraint con JOIN rels r ON r.oid = con.conrelid
     WHERE con.contype <> 'n'   -- PG18 materialises NOT NULL as a constraint row; PG17 does not
    UNION ALL
    SELECT 'view|' || r.nspname || '.' || r.relname || '|' || CAST(r.relkind AS text)
           || '|' || md5(lower(regexp_replace(pg_get_viewdef(r.oid, true), '\\s+', ' ', 'g')))
      FROM rels r
     WHERE r.relkind IN ('v', 'm')"""

_NOT_A_CAGG = """
       AND NOT EXISTS (SELECT 1 FROM caggs g
                        WHERE g.view_schema = r.nspname AND g.view_name = r.relname)"""

_AFTER_VIEW = """
    UNION ALL
    SELECT 'function|' || s.nspname || '.' || p.proname
           || '(' || pg_get_function_identity_arguments(p.oid) || ')'
           || '|' || COALESCE(pg_get_function_result(p.oid), '-')
           || '|' || CAST(p.prokind AS text)
           || '|' || md5(regexp_replace(COALESCE(p.prosrc, ''), '\\s+', ' ', 'g'))
      FROM pg_proc p JOIN scope s ON s.nspoid = p.pronamespace
     WHERE NOT EXISTS (SELECT 1 FROM pg_depend d
                        WHERE d.classid = 'pg_proc'::regclass AND d.objid = p.oid
                          AND d.deptype = 'e')
    UNION ALL
    SELECT 'grant|' || r.nspname || '.' || r.relname
           || '|' || CASE WHEN acl.grantee = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(acl.grantee) END
           || '|' || CASE WHEN bool_or(acl.privilege_type IN ('SELECT', 'USAGE')) THEN 'R' ELSE '' END
           || CASE WHEN bool_or(acl.privilege_type IN ('INSERT', 'UPDATE', 'DELETE', 'TRUNCATE'))
                   THEN 'W' ELSE '' END
      FROM rels r, LATERAL aclexplode(r.relacl) acl
     WHERE acl.grantee <> r.relowner
     GROUP BY r.nspname, r.relname, acl.grantee
    HAVING bool_or(acl.privilege_type IN ('SELECT', 'USAGE', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE'))
    UNION ALL
    SELECT 'defacl|' || s.nspname || '|' || CAST(da.defaclobjtype AS text)
           || '|' || CASE WHEN acl.grantee = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(acl.grantee) END
           || '|' || CASE WHEN bool_or(acl.privilege_type IN ('SELECT', 'USAGE')) THEN 'R' ELSE '' END
           || CASE WHEN bool_or(acl.privilege_type IN ('INSERT', 'UPDATE', 'DELETE', 'TRUNCATE'))
                   THEN 'W' ELSE '' END
           || CASE WHEN bool_or(acl.privilege_type = 'EXECUTE') THEN 'X' ELSE '' END
      FROM pg_default_acl da JOIN scope s ON s.nspoid = da.defaclnamespace,
           LATERAL aclexplode(da.defaclacl) acl
     WHERE acl.grantee <> da.defaclrole
     GROUP BY s.nspname, da.defaclobjtype, acl.grantee
    HAVING bool_or(acl.privilege_type IN ('SELECT', 'USAGE', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE',
                                          'EXECUTE'))"""

_TIMESCALE_KINDS = """
    UNION ALL
    SELECT 'hypertable|' || d.hypertable_schema || '.' || d.hypertable_name
           || '|' || CAST(d.dimension_number AS text) || '|' || d.column_name
           || '|' || COALESCE(CAST(d.time_interval AS text), CAST(d.integer_interval AS text), '-')
      FROM timescaledb_information.dimensions d JOIN scope s ON s.nspname = d.hypertable_schema
    UNION ALL
    SELECT 'cagg|' || g.view_schema || '.' || g.view_name || '|' || CAST(g.materialized_only AS text)
           || '|' || g.hypertable_schema || '.' || g.hypertable_name
      FROM caggs g JOIN scope s ON s.nspname = g.view_schema
    UNION ALL
    SELECT 'policy|' || t.target || '|' || j.proc_name
           || '|' || COALESCE(CAST(j.config - 'hypertable_id' - 'mat_hypertable_id' AS text), '-')
      FROM timescaledb_information.jobs j
      CROSS JOIN LATERAL (
          SELECT COALESCE(g.view_schema, j.hypertable_schema) AS target_schema,
                 COALESCE(g.view_schema || '.' || g.view_name,
                          j.hypertable_schema || '.' || j.hypertable_name) AS target
            FROM (SELECT 1) one
            LEFT JOIN caggs g ON g.materialization_hypertable_schema = j.hypertable_schema
                             AND g.materialization_hypertable_name = j.hypertable_name
      ) t
      JOIN scope s ON s.nspname = t.target_schema
     WHERE j.proc_name LIKE 'policy\\_%'"""

_TAIL = """
) q
"""

#: The listing with the TimescaleDB kinds (needs the extension's `timescaledb_information` views).
TIMESCALE_SQL = _SCOPE + _CAGGS + _BEFORE_VIEW + _NOT_A_CAGG + _AFTER_VIEW + _TIMESCALE_KINDS + _TAIL
#: The listing on a plain Postgres: the same kinds less hypertable / cagg / policy.
POSTGRES_SQL = _SCOPE + _BEFORE_VIEW + _AFTER_VIEW + _TAIL


async def catalog_lines(session: Any, schemas: tuple[str, ...] | list[str], *, timescale: bool = True) -> list[str]:
    """Every listing line for the objects in `schemas`, sorted. Pins search_path to pg_catalog for the
    caller's transaction (`set_config(..., true)` == SET LOCAL)."""
    await session.execute(text("SELECT set_config('search_path', 'pg_catalog', true)"))
    res = await session.execute(text(TIMESCALE_SQL if timescale else POSTGRES_SQL), {"schemas": list(schemas)})
    return sorted(str(r[0]) for r in res.all())


async def live_policies(session: Any) -> dict[str, set[str]]:
    """The user retention/compression policies the TimescaleDB catalog is running, by kind."""
    res = await session.execute(
        text(
            "SELECT proc_name, hypertable_schema || '.' || hypertable_name AS tbl "
            "FROM timescaledb_information.jobs "
            "WHERE proc_name = ANY(:procs) AND hypertable_name IS NOT NULL"
        ),
        {"procs": sorted(KIND_FOR_PROC)},
    )
    out: dict[str, set[str]] = {k: set() for k in KINDS}
    for proc, tbl in res.all():
        kind = KIND_FOR_PROC.get(str(proc))
        if kind:
            out[kind].add(str(tbl))
    return out


async def hypertables(session: Any) -> set[str]:
    """Every hypertable the catalog has, schema-qualified: tells a LOST policy from a STALE declaration."""
    res = await session.execute(
        text("SELECT hypertable_schema || '.' || hypertable_name AS tbl FROM timescaledb_information.hypertables")
    )
    return {str(r[0]) for r in res.all()}
