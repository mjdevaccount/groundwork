"""The research service's outbound HTTP clients, one per upstream.

WHERE only: what to ask and what an answer means lives in `research.usecases`; each class here
satisfies one of its ports (`usecases.ports.SearchProvider`, `Renderer`, `PlainFetch`,
`usecases.quotes.MetaFetch`, `usecases.readiness.Probe`). Every client is built on
`platform_kit.http.sync_client` with the consumer's `RequestCounter`, so each request lands in the
consumer's per-client series (`client=<label>`); the label is fixed here, one per client. `inner=`
takes an `httpx.MockTransport` in tests. Needs the `research` extra.
"""
