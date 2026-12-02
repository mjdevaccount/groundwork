"""AuthStore: the only SQL for the auth surfaces (extra `[sql]`): the would-be-denial ledger, the
managed role table, and the rollout gate's observation window.

THE TABLES ARE THE CONSUMER'S: each schema-qualified name is passed in (validated -- it is
interpolated), and `ddl()` returns the shapes this store expects, for a consumer's migration or a
test. Nothing here decides policy: it stores and returns rows; `policy` and `readiness` decide what
they mean. Postgres only (partial unique indexes, arrays).

THE DENIAL LEDGER IS KEYED BY TWO PARTIAL UNIQUE INDEXES (`principal_id IS NOT NULL` and `IS NULL`),
so a flush is TWO statements: Postgres infers a partial index only when ON CONFLICT repeats its
predicate, and NULLs are distinct in a unique index, so one key with `principal_id` in it would make
every anonymous denial a fresh row. A bare `ON CONFLICT (cols)` matches neither index and fails the
first time there is something to record -- a gate that goes blind exactly when it finds something.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text

from platform_kit.sqlkit import qualified

from .readiness import denial_key

_KEY = "config_hash, path, method, permission, principal_kind, principal_id, client_ip, user_agent"
_ANON_KEY = "config_hash, path, method, permission, principal_kind, client_ip, user_agent"


def ddl(*, denials: str, roles: str, observation: str) -> tuple[str, ...]:
    """CREATE TABLE / INDEX IF NOT EXISTS for the three tables this store reads and writes, one
    statement per item (a driver that prepares statements runs one at a time)."""
    d, r, o = (
        qualified(denials, "denial table"),
        qualified(roles, "role table"),
        qualified(observation, "observation table"),
    )
    base = d.rsplit(".", 1)[-1]
    return (
        f"""CREATE TABLE IF NOT EXISTS {d} (
            path text NOT NULL, method text NOT NULL DEFAULT '', permission text NOT NULL,
            principal_kind text NOT NULL, principal_id text, client_ip text NOT NULL DEFAULT '',
            user_agent text NOT NULL DEFAULT '', config_hash text NOT NULL DEFAULT '',
            n bigint NOT NULL DEFAULT 0, first_seen timestamptz NOT NULL DEFAULT now(),
            last_seen timestamptz NOT NULL DEFAULT now())""",
        f"""CREATE UNIQUE INDEX IF NOT EXISTS {base}_caller_uk ON {d} ({_KEY}) WHERE principal_id IS NOT NULL""",
        f"""CREATE UNIQUE INDEX IF NOT EXISTS {base}_caller_anon_uk ON {d} ({_ANON_KEY}) WHERE principal_id IS NULL""",
        f"""CREATE TABLE IF NOT EXISTS {r} (
            email text PRIMARY KEY, role text NOT NULL, note text, granted_by text,
            granted_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now())""",
        f"""CREATE TABLE IF NOT EXISTS {o} (
            id smallint PRIMARY KEY DEFAULT 1 CHECK (id = 1), checks_total bigint NOT NULL DEFAULT 0,
            attributed_total bigint NOT NULL DEFAULT 0, config_hash text NOT NULL DEFAULT '',
            machine_write_paths text[] NOT NULL DEFAULT '{{}}',
            window_started_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now())""",
    )


class AuthStore:
    """One session, three consumer-named tables."""

    def __init__(self, session: Any, *, denials: str, roles: str, observation: str) -> None:
        self._session = session
        self.denials: str = qualified(denials, "denial table")
        self.roles: str = qualified(roles, "role table")
        self.observation: str = qualified(observation, "observation table")

    async def _all(self, sql: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        return [dict(r) for r in (await self._session.execute(text(sql), params or {})).mappings().all()]

    async def _one(self, sql: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
        r = (await self._session.execute(text(sql), params or {})).mappings().first()
        return dict(r) if r else None

    # ---- the would-be-denial ledger (the rollout gate's durable memory) ----

    async def flush_denials(self, rows: list[dict[str, Any]], *, config_hash: str) -> None:
        """Add per-process DELTAS (`policy.DenialLedger.take_denials`), each stamped with the config
        hash it was JUDGED UNDER.

        Counts are ADDED, and `last_seen` advances whenever a flush carries a new denial. Never SET a
        running total here: a restart zeroes the process's total, so a caller still being refused
        would count up from 0 under the stored figure, `n` would never grow and `last_seen` would
        never move -- the readiness window would read zero while the denials go on."""
        if not rows:
            return
        stamped = [{**r, "config_hash": config_hash} for r in rows]
        for predicate, key, batch in (
            ("principal_id IS NOT NULL", _KEY, [r for r in stamped if r.get("principal_id") is not None]),
            ("principal_id IS NULL", _ANON_KEY, [r for r in stamped if r.get("principal_id") is None]),
        ):
            if not batch:
                continue
            await self._session.execute(
                text(f"""
                INSERT INTO {self.denials} (path, method, permission, principal_kind, principal_id,
                                            client_ip, user_agent, config_hash, n, last_seen)
                VALUES (:path, :method, :permission, :principal_kind, :principal_id,
                        :client_ip, :user_agent, :config_hash, :n, now())
                ON CONFLICT ({key}) WHERE {predicate} DO UPDATE
                   SET n = {self.denials}.n + EXCLUDED.n,
                       last_seen = CASE WHEN EXCLUDED.n > 0
                                        THEN now() ELSE {self.denials}.last_seen END
                """),
                batch,
            )

    async def denial_summary(self, *, config_hash: str, window_seconds: int) -> dict[str, Any]:
        """Denials under the CURRENT rule set: `total` and `distinct_kinds` inside the soak window
        (what the readiness bar reads; an all-time sum could never fall, so a fixed caller could
        never clear the gate), `all_time` beside it so history is never silently dropped."""
        r = await self._one(
            f"""
            SELECT COALESCE(SUM(n) FILTER (WHERE last_seen >= now() - make_interval(secs => :w)), 0)::bigint
                       AS total,
                   COUNT(*) FILTER (WHERE last_seen >= now() - make_interval(secs => :w))::int
                       AS distinct_kinds,
                   COALESCE(SUM(n), 0)::bigint AS all_time,
                   MIN(first_seen) AS since,
                   MAX(last_seen) AS last
              FROM {self.denials} WHERE config_hash = :h
            """,
            {"h": config_hash, "w": max(1, int(window_seconds))},
        )
        return r or {"total": 0, "distinct_kinds": 0, "all_time": 0, "since": None, "last": None}

    async def top_denials(self, *, config_hash: str, window_seconds: int, limit: int = 20) -> list[dict[str, Any]]:
        """The per-caller breakdown, still-denying callers (`in_window`) first. Same shape as
        `policy.DenialLedger.top()`: `what` and `count` come from the one shared `denial_key`, so a
        reader cannot tell which source answered."""
        rows = await self._all(
            f"""
            SELECT path, method, permission, principal_kind, principal_id,
                   client_ip, user_agent, n, last_seen,
                   (last_seen >= now() - make_interval(secs => :w)) AS in_window
              FROM {self.denials} WHERE config_hash = :h
             ORDER BY in_window DESC, n DESC LIMIT :lim
            """,
            {"h": config_hash, "lim": limit, "w": max(1, int(window_seconds))},
        )
        for row in rows:
            row["what"] = denial_key(
                path=row.get("path") or "",
                method=row.get("method") or "",
                permission=str(row.get("permission") or ""),
                principal_kind=str(row.get("principal_kind") or ""),
                principal_id=str(row.get("principal_id") or ""),
                client_ip=row.get("client_ip") or "",
                user_agent=row.get("user_agent") or "",
            )
            row["count"] = row.get("n")
        return rows

    async def browser_refusals(self, *, path: str, window_seconds: int) -> dict[str, Any]:
        """Distinct BROWSER callers (a `Mozilla/` user agent) refused on `path` whose newest
        observation is inside the window, under any rule set: was a person turned away?"""
        r = await self._one(
            f"""
            SELECT COUNT(*)::int AS callers, MAX(last_seen) AS last_seen,
                   (ARRAY_AGG(principal_kind || ' from ' || COALESCE(client_ip, '?')
                              ORDER BY last_seen DESC))[1] AS newest
              FROM {self.denials}
             WHERE path = :p AND user_agent LIKE 'Mozilla/%'
               AND last_seen >= now() - make_interval(secs => :w)
            """,
            {"p": path, "w": max(1, int(window_seconds))},
        )
        return r or {"callers": 0, "last_seen": None, "newest": None}

    # ---- the managed role table (satisfies `users.UserStore`) ----

    async def list_users(self) -> list[dict[str, Any]]:
        return await self._all(
            f"SELECT email, role, note, granted_by, granted_at, updated_at FROM {self.roles} ORDER BY email"
        )

    async def role_map(self) -> dict[str, str]:
        """email -> role, for `roles.RoleResolver.set_db_roles`."""
        return {r["email"]: r["role"] for r in await self._all(f"SELECT email, role FROM {self.roles}")}

    async def upsert_user(self, *, email: str, role: str, note: str | None, granted_by: str | None) -> None:
        await self._session.execute(
            text(f"""
            INSERT INTO {self.roles} (email, role, note, granted_by)
            VALUES (:email, :role, :note, :granted_by)
            ON CONFLICT (email) DO UPDATE
               SET role = EXCLUDED.role, note = EXCLUDED.note,
                   granted_by = EXCLUDED.granted_by, updated_at = now()
            """),
            {"email": email.strip().lower(), "role": role, "note": note, "granted_by": granted_by},
        )

    async def delete_user(self, email: str) -> None:
        await self._session.execute(text(f"DELETE FROM {self.roles} WHERE email = :e"), {"e": email.strip().lower()})

    async def count_owners(self) -> int:
        """Owners in the table: the last-owner lockout guard reads it."""
        r = await self._one(f"SELECT COUNT(*)::int AS n FROM {self.roles} WHERE role = 'owner'")
        return int(r["n"]) if r else 0

    # ---- the observation window (durable across restarts) ----

    async def bump_observation(
        self,
        *,
        checks_delta: int,
        attributed_delta: int,
        config_hash: str,
        machine_write_paths: list[str] | None = None,
    ) -> dict[str, Any]:
        """Add this process's checks to the running total, and RESET the window when the declared
        rule set changed: watching one configuration is no evidence for another. The window lives in
        the table, not in process memory, so it survives a deploy."""
        o = self.observation
        changed = f"{o}.config_hash IS DISTINCT FROM EXCLUDED.config_hash"
        r = await self._one(
            f"""
            INSERT INTO {o} (id, checks_total, attributed_total, config_hash,
                             machine_write_paths, window_started_at, updated_at)
            VALUES (1, :d, :a, :h, :mw, now(), now())
            ON CONFLICT (id) DO UPDATE SET
                checks_total = CASE WHEN {changed} THEN EXCLUDED.checks_total
                                    ELSE {o}.checks_total + EXCLUDED.checks_total END,
                attributed_total = CASE WHEN {changed} THEN EXCLUDED.attributed_total
                                    ELSE {o}.attributed_total + EXCLUDED.attributed_total END,
                machine_write_paths = CASE WHEN {changed} THEN EXCLUDED.machine_write_paths
                                    ELSE ARRAY(SELECT DISTINCT unnest({o}.machine_write_paths
                                                                      || EXCLUDED.machine_write_paths)) END,
                window_started_at = CASE WHEN {changed} THEN now() ELSE {o}.window_started_at END,
                config_hash = EXCLUDED.config_hash,
                updated_at = now()
            RETURNING window_started_at, checks_total, attributed_total, config_hash, machine_write_paths
            """,
            {
                "d": max(0, int(checks_delta)),
                "a": max(0, int(attributed_delta)),
                "h": config_hash,
                "mw": list(machine_write_paths or []),
            },
        )
        return r or {}
