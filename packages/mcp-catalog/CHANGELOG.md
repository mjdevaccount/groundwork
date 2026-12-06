# Changelog: mcp-catalog

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Releases are tagged
`mcp-catalog-vX.Y.Z`.

## [Unreleased]

## [0.5.0]

### Added

- `source.kind: snapshot`: `path` names committed `tools/list` snapshot files (`{"tools": [...]}`),
  each tool's toolset read from `_meta[toolset_meta]` (required for this kind, refused for
  `csharp`). For a server whose tool NAMES come from configuration, such as a kit server each
  consumer prefixes, no source scan can read them; the consumer's contract snapshot (pinned to the
  built server by its own CI) is the served set. A missing or unreadable file, no tools, or a tool
  with no name or no toolset is `Blind`; a name listed twice is `source-duplicate`. The same
  `source-uncatalogued` / `source-missing` / `source-retired` / `source-toolset` findings follow.
- `rules.snapshot_tools`.

## [0.4.0]

### Added

- A server's `source.path` may list several C# roots, for a server composed from its own tree and
  a kit consumed by source (one gateway serving local servers and a public kit's). Each root may
  use the layout's `{placeholders}` (`{repos_root}/<kit>/Servers` finds the kit beside the main
  checkout, from any worktree). The served set is the union; a tool two roots both serve is a
  `source-duplicate` finding (the first root listed keeps it). A root that is missing or holds no
  `[McpServerTool]` is `Blind`, never an empty tree, and a placeholder with no values given is
  `Blind`. A placeholder that expands to nothing, refers to itself or does not decode is `Blind`
  too (an empty one would otherwise make the repository root a source root). The schema takes a
  string as before, or a non-empty list of unique strings.
- `rules.source_tools` (the composed served set) and `rules.source_findings(..., vars_)`; `run`
  passes its vars.

## [0.3.0]

### Added

- `transcript_cache`: the transcript walk (`due_files`) and the per-file cache (`FileCache`) the
  scanners now share. A transcript only grows, and a scanner's extract of one file depends on that
  file alone, so an entry stamped with the file's (size, mtime_ns) is trusted until either changes;
  `save` keeps only the entries used this run (atomic write), and a corrupt or other-version cache
  is a `reset (...)` note, never a crash. Entries are stored zlib-compressed (`FORMAT`) and decoded
  only when hit -- a month of transcripts as plain JSON was 231 MB on disk and ~900 MB of memory
  to load -- and an entry that does not decode is a miss, so the file is read again.
- `usage_scan.scan(..., cache_path=)` and `usage --cache`: the usage scan is incremental. Each file
  is reduced to a window-free `extract` (calls, results, served-tools deltas, in file order) that is
  cached and replayed through the same dedup and window rules, so the counts are identical with or
  without a cache (every scan test runs plain, cold and warm and must agree). `Scan` gains `read`,
  `cached` and `cache` (defaulted, so positional construction still works), and the JSON report a
  `scan` block with them. An unreadable file is not cached. The cache version folds in
  `subcommands`, since the command shapes depend on it.

### Changed

- `toolsearch_scan` uses `transcript_cache`; its private `_load_cache`/`_save_cache` are gone and
  `CACHE_VERSION` is 3 and entries are now compressed (`z`), so a 0.2.x cache is discarded once
  (the first run after upgrading reads cold; under a reading budget it may report PARTIAL once).
- A failed cache write is `cache: "save failed (...)"`, never a raise: the scan is complete either
  way and the next run reads those files again.

## [0.2.1]

### Fixed

- `select.not_found` counted names the search DID return: it was computed from the stored query,
  which is cut at `QUERY_CAP` (200 chars) mid-name, and the stored match list, cut at `MATCH_CAP`.
  On live transcripts 182 loads hit the cap and most of the column was those fragments (`mcp__`
  x32). Each `select:` event now carries its own `not_found`, computed from the full query and
  match list before either is capped; `CACHE_VERSION` is 2, so a 0.2.0 cache is discarded.

### Changed

- `requested` moved from `toolsearch` to `toolsearch_scan` (no consumer outside the package).

## [0.2.0]

### Added

- `toolsearch_scan` and `toolsearch`: the ToolSearch meter. Each deferred-tool search in the
  transcripts is classified from what the same transcript does next -- `zero` (matched nothing),
  `called`, `miss` (a keyword search whose turn then called a deferred tool it did not match:
  `wanted`), `unused`, `unknown`, `error` -- with re-searches counted. `summarize` reports keyword
  searches and `select:` loads apart (a search that matches nothing returns success, so a failure
  rate never saw a miss): hit and miss rates (None, never 0, with nothing to rate), per server,
  per query term, the most-missed queries and the `select:` names not found. The scan is
  incremental (a per-file cache keyed by size and mtime; an unchanged transcript is not read
  again) and bounded (`budget_s`; files left over are `pending` and the report says `complete:
  false`). `judge` makes findings only against thresholds the caller sets; unreadable
  transcripts are always a finding.
- `usage --toolsearch [--toolsearch-cache P] [--toolsearch-budget S] [--toolsearch-miss-max R]
  [--toolsearch-unused-max R]`: the meter beside the usage report (JSON key `toolsearch`).
- `usage_scan.parse_records` and `MARKERS`: the transcript line reader, public for the meter.

## [0.1.0]

### Added

- `catalog`: `load_catalog`, the packaged `catalog.schema.json` (JSON Schema 2020-12) and
  `schema_findings`; `Index` resolves a tool reference (`mcp__<prefix>__<tool>`) to its server,
  including connector-hosted servers and renamed tools.
- `layout`: `mcp-catalog.toml` at the repository root says where the catalog, the baseline, the
  agent charters and the hook scripts live, and which variables a render may substitute
  (`[vars]`, `[vars_from_file]`, built-ins `repo_root`, `repos_root`, `home`).
- `render`: one catalog entry to a Claude Code `mcpServers` block, a Claude Desktop config, and an
  agentgateway authorization profile (`mcp.tool.target` / `mcp.tool.name` rules per target);
  `strays` names declared servers configured user-wide in Claude Code that the catalog scopes
  elsewhere (agent, project, connector).
- Checks, each a list of `Finding(key, message)`: agent charters' `tools:` vs the catalog
  (`agents`), literal tool names in hook scripts and C# tool sources and the naming conventions
  (`rules`), live client and project configs vs the render (`clients`), plugin hook matchers
  (`plugins`), a gateway's served profile vs the catalog (`gateway`: names compared as
  (target, tool) pairs, the git reader injected and named in each message by its ref).
- `baseline`: a shrink-only baseline of accepted findings; `--against REF` refuses growth.
- `run.check` and the `mcp-catalog` CLI: `check`, `render`, `render-charter`, `render-desktop`,
  `render-gateway`, `strays`, `usage`. Exit 0 clean, 1 findings or a refused write, 2 could not
  look (a missing file, an unreadable config, a hooks glob that matches nothing), never 0 for a
  check that did not run. A probe that fails is a `probe-failed` finding (exit 1); `check --live`
  with no probe says the probe did not run. An absent client config (a read that finds no file; a
  denied read is still exit 2) is read as empty, and said when nothing is expected there: each server
  the catalog expects there is `client-missing`.
- `layout`: optional `install_hint`, named in the installed-charter findings.
- `usage`: a meter over Claude Code transcripts (`~/.claude/projects/*/*.jsonl`): calls per server
  and per tool over a window, judged against each server's catalog tier; `usage_report` lays out
  the table (with repeated shell shapes and hook blocks as a browsing aid) and the JSON document.
- `examples/`: a worked catalog with made-up servers, charters and hooks, and the committed
  golden renders it must reproduce.
