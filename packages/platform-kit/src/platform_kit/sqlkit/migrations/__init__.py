"""A numbered-SQL migration tree held to account against the live database it built.

A migrator that applies every file above the ledger's highest version and exits 0 whatever it did
leaves four things that read as "fine" everywhere: an image carrying a migration that never ran, a
ledger row whose file is gone, a file edited after it was applied, and catalog state (an object, a
grant, a background policy) that no file describes. Each module below names one of them as a
verdict a watch can land.

    files          the tree: `NNN_slug.sql` discovery, the highest bundled version
    ledger         files vs ledger rows (sha256 of the BYTES + who applied it): applied / unverifiable /
                   edited / pending / orphan, the verdict and its `Probe`
    rollback       a migration's `-- ROLLBACK-BEGIN/END` block run AND the ledger moved, in one
                   transaction, refused unless the version is the live max and the block is runnable
    catalog        the live catalog vs the fingerprint a fresh replay produced, through an allowlist
                   whose every entry says why
    policies       background retention/compression policies the files DECLARE (replayed in order,
                   so a later remove out-votes an earlier add) vs the ones the database RUNS
    ledger_store   `[sql]`: the ledger table's reads and the rollback's three writes
    catalog_store  `[sql]`: the fingerprint listing, the running policies, the hypertables

Every table name, schema list, directory, message hint and watch id is the caller's argument. The
ledger shape the reads expect (`version`, `slug`, `applied_at`, `sha256`, `applied_by`, plus an
append-only events table) is documented by `ledger_store.ddl()`; the DDL is the consumer's
migration. The core modules are the standard library; the two `_store` modules need `[sql]`.
"""
