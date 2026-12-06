"""pr-events: the events a GitHub pull request shows at its head, each said once per (PR, head SHA).

`checks` classifies a head's check runs (a merge queue's own checks are never the PR's red), `query`
is the GraphQL read, `engine` turns reads into events, `gh` reads through the `gh` CLI and `cli` is
the watch command. Importing the package loads none of them.
"""
