"""A research middleware's model-free routes as ONE remote MCP endpoint (`research` extra).

Three tools, `search`, `reddit` and `evidence`, each a thin pass-through to the middleware's
`POST /search` / `POST /evidence`. Neither route calls a language model, so an MCP client gets
ranked web results without a model in its hot path.

THREE LAYERS, each independent:
  1. An identity-aware proxy (Cloudflare Access) fences the public hostname.
  2. This process verifies the proxy's signed assertion (`Cf-Access-Jwt-Assertion`) on every route
     but GET /healthz and GET /readyz, through an injected `TokenVerifier`, and refuses to start
     without the team domain and an audience (`domain.identity.build_config`).
  3. The middleware bearer is held by the consumer's upstream adapter and sent upstream; no client
     config ever contains it.

CALLER IS THE AUTHENTICATED IDENTITY, never a tool argument (`domain.identity.caller_for`).

Layout: domain/ (identity, bounds: pure) · usecases/ (relay: the gated upstream call and its log
line; readiness: /readyz) · routers/ (guard, tools, app: the ASGI surface). The consumer keeps the
composition root: config from its env, the upstream HTTP adapter, the verifier, the server's name
and instructions, the uvicorn run and the heartbeat.
"""
