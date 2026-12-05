"""Web research: the stores behind a search/fetch/evidence service and the rules they apply.

`domain` is pure (text normalisation, chunking, search lanes, the fetch policy, the mirror specs);
`repositories` owns every SQLite statement (fetch cache, knowledge, call ledger, memory, signal
full-text) and the Postgres mirror's (`mirror_repo`, its DDL `mirror_schema.sql`). Needs the
`research` extra.
"""
