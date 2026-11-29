# content-data

A domain-neutral content core for Python: a domain's content sources declared as DATA (one
`content.yaml`), validated against source kinds that plugins register, with prompt packs pinned by
version and fingerprinted once. A conformance kit lets a domain prove, offline, that every source it
declares can be called stale by something outside it and normalizes its recorded input. It owns no
table, no schedule and no process: the host composes it at its composition root.

> Status: pre-1.0. A package of the [groundwork](https://github.com/mjdevaccount/groundwork) workspace, released by the tag
> `content-data-vX.Y.Z`. Pin the tag and the subdirectory:
>
> ```toml
> [tool.uv.sources]
> content-data = { git = "https://github.com/mjdevaccount/groundwork", tag = "content-data-v0.4.0", subdirectory = "packages/content-data" }
> ```
>
> content-data names platform-kit, so a uv consumer that also names platform-kit (or
> pack-contracts) pins it at the SAME tag (workspace README, "Consuming several packages").

## The pieces

| module | what it is | extra |
|---|---|---|
| `registry.model` | the `content.yaml` model: `SourceBase` (a domain subclasses it), `Rights`, `Cadence`, `Freshness`; `build(kinds, base=)` returns the model over the registered kinds, one discriminated union on `kind:`, `extra="forbid"` all the way down | — |
| `registry.loader` | `load(path, base=, spec=, pin=, builtins=)`: discover plugins, validate, resolve every pack ref, build one lane spec per source; EVERY defect raises `ContentRegistryError`, all of them at once | — |
| `registry.plugins`, `registry.hookspecs`, `registry.kinds` | the `content_data` entry-point group (`register_sources`, `register_packs`) over platform-kit's loader; the built-in kinds and their offline normalizers | — |
| `registry.packs` | a prompt pack as one artifact with one identity, `pack_sha` (sha256 over the pack's file bytes in a fixed order); an `agent.yaml` snapshot and output schema drift-checked at load | `evals` (grader dataset, AgentSpec) |
| `registry.configs` | a pack-contributed `content_config` (platform-kit's pack loader) as the loader's arguments | — |
| `registry.schema` | `content.schema.json` rendered from the same model the boot validates with | — |
| `conformance` / `testing` | the kit a domain's CI runs over its own registry and SYNTHETIC fixtures; `FakeRuns`, `unbound()` | — |
| `ports` | the `RunLedger` port and the once-per-process binding (`bind`, `ports`; unbound RAISES) | — |
| `observe` | the report hook: the host installs a sink, the core reports `degraded(reason)` and `note(**attrs)` | — |
| `mail.domain`, `mail.sources` | the `Email` row; a Gmail dlt source with a per-message SKIP / RETRY / FAIL policy | `gmail` |
| `rag.vectors` | an ok embed result as vectors (`EmbedError` otherwise) and pgvector's input literal | — |
| `repositories.base` | `SqlRepository`: one session-bound base with four execute shapes | `db` |

## Rules it keeps

- **Everything domain-shaped is an argument**: the source model, the lane spec, the plugin pin,
  the embedder, the dlt destination, the `RunLedger`, the report sink.
- **The core is light**: an extra's library is imported at module scope only by that extra's
  modules (an import-linter contract in the workspace `pyproject.toml`).
- **Fixtures are SYNTHETIC.** The conformance kit refuses a fixture that is not marked so.
