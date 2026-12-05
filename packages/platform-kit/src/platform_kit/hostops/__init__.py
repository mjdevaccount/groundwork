"""hostops: the generic half of a box's operations API (core, standard library).

A box that exposes its operations (deploy, restart, exec) over an authenticated API needs the same
few mechanisms whatever runs on it. This package holds them; the verbs, the policy and the values
stay in the site repository that pins a release of this kit.

- `fence`: the server-side change fence. One mode file (off / observe / enforce), a decision per
  call against an injected evaluator, and a record of every decision (audit line, counters in a
  node_exporter textfile, a push when a reason crosses the fence).
"""
