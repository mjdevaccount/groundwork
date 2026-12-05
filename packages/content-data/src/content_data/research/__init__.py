"""Web research: the stores behind a search/fetch/evidence service and the rules they apply.

`domain` is pure (text normalisation, chunking, search lanes, the fetch policy); `repositories`
owns every SQLite statement (fetch cache, knowledge, call ledger, memory, signal full-text). Needs
the `research` extra.
"""
