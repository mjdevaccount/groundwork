# Changelog: mcp-catalog

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Releases are tagged
`mcp-catalog-vX.Y.Z`.

## [Unreleased]

## [0.1.0]

### Added

- `catalog`: `load_catalog`, the packaged `catalog.schema.json` (JSON Schema 2020-12) and
  `schema_findings`; `Index` resolves a tool reference (`mcp__<prefix>__<tool>`) to its server,
  including connector-hosted servers and renamed prefixes.
- `layout`: `mcp-catalog.toml` at the repository root says where the catalog, the baseline, the
  agent charters and the hook scripts live, and which variables a render may substitute
  (`[vars]`, `[vars_from_file]`, built-ins `repo_root`, `repos_root`, `home`).
- `render`: one catalog entry to a Claude Code `mcpServers` block, a Claude Desktop config, and an
  agentgateway authorization profile (`mcp.tool.target` / `mcp.tool.name` rules per target);
  `strays` names configured servers the catalog does not declare.
- Checks, each a list of `Finding(key, message)`: agent charters' `tools:` vs the catalog
  (`agents`), literal tool names in hook scripts and C# tool sources and the naming conventions
  (`rules`), live client and project configs vs the render (`clients`), plugin hook matchers
  (`plugins`), a gateway's served profile vs the catalog (`gateway`, the git reader injected).
- `baseline`: a shrink-only baseline of accepted findings; `--against REF` refuses growth.
- `run.check` and the `mcp-catalog` CLI: `check`, `render`, `render-charter`, `render-desktop`,
  `render-gateway`, `strays`, `usage`. Exit 0 clean, 1 findings or a refused write, 2 could not
  look (a missing file, an unreadable config, a probe that failed), never 0 for a check that did
  not run.
- `usage`: a meter over Claude Code transcripts (`~/.claude/projects/*/*.jsonl`): calls per server
  and per tool over a window, judged against each server's catalog tier.
- `examples/`: a worked catalog with made-up servers, charters and hooks, and the committed
  golden renders it must reproduce.
