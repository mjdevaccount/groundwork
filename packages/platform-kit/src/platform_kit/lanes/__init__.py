"""platform_kit.lanes -- ingest lanes: declare them, gate them, judge them, land them.

    spec        LaneSpec + LaneVocab + LaneRegistry: a lane as declaration, checked against the
                consumer's estate names (stdlib)
    gate        SourceGate: switched off / input absent, reads injected (stdlib)
    freshness   the output-age verdict, a closed state list, the Clock protocol (stdlib)
    land        land_and_promote + Heartbeat (extra `[dlt]`)
    destination nolock_postgres, the DELETE-not-TRUNCATE dlt destination (extra `[dlt]`)

Importing this package imports nothing optional; `land` and `destination` need `platform-kit[dlt]`.
Every table, every consumer name list and the clock are inputs.
"""
