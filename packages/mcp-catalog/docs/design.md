# mcp-catalog: design

## The problem

An MCP tool is named in many places that nothing ties together: each client's config, agent
charters (`tools:` allow-lists and inline `mcpServers:`), hook scripts that match tool names,
plugin hook matchers, the tool attributes in a server's own source, and a gateway's authorization
profile when a remote client reaches the servers through one. A rename in one place leaves the
others pointing at a tool that no longer exists, and nothing fails: a hook that matches a dead
name never fires, a charter that allows a dead name loads nothing, a gateway rule that names a
dead tool serves nothing. A guard that cannot fire looks exactly like a guard that works.

## The shape

One YAML catalog is the source. Everything else is either **rendered** from it (client configs,
charter launch blocks, gateway rules) or **checked** against it (charters, hooks, sources, live
configs, plugin matchers, a gateway's served profile).

```
            catalog.yaml  (schema-validated first; a schema failure stops every other check)
                 |
     +-----------+-------------+-----------------+
     | render                  | check           | usage
     v                         v                 v
 client configs        Finding(key, message)   calls per server/tool
 charter mcpServers    -> baseline (shrink-only) vs each tier
 gateway rules         -> exit 0 / 1 / 2
```

### Modules (import-linter `mcp-catalog-layers`, top to bottom)

| layer | modules | role |
|---|---|---|
| entry | `cli` | the `mcp-catalog` command and `main(argv, *, root, probe, extra, out, stdin)` |
| composition | `run`, `usage` | `run.check` runs every check and judges the baseline; `usage` meters transcripts |
| checks | `rules`, `plugins`, `gateway`, `toolsearch` | charters, hooks, C# sources, conventions; plugin matchers; gateway profiles; the ToolSearch counts and findings |
| readers | `agents`, `clients`, `usage_report`, `toolsearch_scan` | charter frontmatter and render; live client configs; the usage table and JSON; each search's outcome, cached per file |
| renders | `render`, `baseline`, `usage_scan` | catalog to configs; the baseline file; transcript scan |
| inputs | `catalog`, `layout` | load + schema + `Index`; `mcp-catalog.toml` and placeholder vars |
| floor | `errors` | `Finding`, `Blind`, `Refused`, the exit codes |

## Seams a consumer plugs into

- **Layout** (`mcp-catalog.toml`): where the catalog, baseline, charter manifest and hook globs
  are, the charter mark line, `install_hint` (how this repository installs its charters, named in
  an `installed-missing` / `installed-drift` message), and placeholder variables (`[vars]`, and
  `[vars_from_file]` for a value another tool writes, read only when a render needs it).
- **Probe** (`agents.Probe = (argv, cwd) -> set[str]`): starting a server to list its tools is the
  consumer's (it knows the transport and the credentials). A probe that raises `ProbeFailed` or
  `OSError` is a `probe-failed` finding (exit 1), never an empty tool list. With no probe,
  `check --live` prints `probe: not run ...` before its summary; an inline server the probe cannot
  start (not stdio) is said the same way (`probe: skipped ...`).
- **Gateway reader** (`gateway.Reader`): reading the gateway's config at a git ref is the
  consumer's; `gateway.git_reader(repos_root, ref)` is the default, and a reader with a `ref`
  attribute has it named in every message (`<repo> <ref>:<path>`).
- **Extra checks** (`run.Check = (Index, Layout) -> list[Finding]`): a consumer's private checks
  join the same baseline and exit code.

## Failure model

| what fails silently | where it lands | what watches it |
|---|---|---|
| a renderer change alters a client's config | the user's config, at the next write | `examples/golden/*` compared byte for byte in CI; the live check compares every config to the render |
| a check cannot read its input | would read as "no findings" | every unreadable input raises `Blind`: exit **2**, never 0; a crash is also 2. An ABSENT client config is a fact (read as empty, so each server expected there is `client-missing`), a hooks glob that matches nothing is `Blind` |
| a message the console cannot encode | the exit code (a print that raises becomes a crash) | `cli.guarded` reconfigures stdout and stderr to `backslashreplace` first |
| a write half-lands | a client config | writers swap whole files atomically and re-read what landed |
| a finding is accepted and forgotten | the baseline | the baseline is shrink-only; stale lines are reported; `--against REF` refuses growth |
| a gateway serves a tool nobody reviewed | the remote client | `gateway-extra` / `gateway-missing` findings, and a server with no live tool refuses to render (a route with no rules serves everything) |
| a tool nobody calls stays loaded | every session's context | `usage` judges calls against each tool's tier |
| a deferred-tool search finds nothing, or the wrong tool | the session (a search that matches nothing returns success) | `usage --toolsearch` classifies every search by what the transcript does next; the report carries its own `complete`, `pending` and `newest`, so a consumer can tell a partial or stale meter from a clean one |

The exit code is the contract a scheduler reads: 0 clean, 1 findings (or a refused write, nothing
written), 2 did not finish looking.

## Not here

The MCP `tools/list` snapshot contract (does a server still serve the tools it promised) is a CI
workflow of its own, kept with the CI tooling. Launchers, credentials and the real catalog stay in
the repository that owns the servers; this package holds the pattern and a worked example.
