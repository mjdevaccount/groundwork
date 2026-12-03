"""Message queues on Postgres. Stdlib only: importing this package needs no extra.

    pgmq    (`[sql]`) the pgmq extension's message operations (send, read, ack, archive, defer,
            depth) and every queue's health from pgmq's own metrics, in one read

A queue name is always an ARGUMENT: the library names no queue, creates none, and owns no DDL but
the optional dead-letter counter `pgmq.dead_letter_ddl()` documents. Durable job state (progress,
cancel, result) is a different shape and lives in `platform_kit.jobs.queue`.
"""

from __future__ import annotations

__all__: list[str] = []
