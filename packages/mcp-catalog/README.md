# mcp-catalog

One declarative catalog for every MCP server and tool a Claude session can load, and the checks
that hold every other place naming a tool to it.

A workstation running Claude Code collects MCP configuration in many places: the user config, each
project's `.mcp.json`, the Claude Desktop config, agent charters with a `tools:` allow-list, hook
scripts that match tool names, plugin hook matchers, and (for a remote connector) a gateway's
authorization profile. Each copy drifts on its own. mcp-catalog makes one YAML file the source and
everything else a render of it or a check against it.

## What it does

- **Schema** (`catalog.schema.json`, packaged): servers, their launch spec per client, their tools,
  tiers and owners, validated before anything else reads the file.
- **Render**: the catalog to a Claude Code `mcpServers` entry, a Claude Desktop config, and an
  agentgateway profile whose rules allow exactly the catalog's tools per target.
- **Checks**: agent charters, hook scripts, C# tool sources (or a committed tools/list snapshot), live client configs, plugin hook
  matchers and a gateway's served profile, each against the catalog; naming conventions.
- **Baseline**: accepted findings in a shrink-only file; `--against REF` refuses one that grew.
- **Usage meter**: calls per server and tool from Claude Code transcripts, against each tier.
- **ToolSearch meter**: how often a deferred-tool search finds the tool the session then calls
  (keyword hit and miss rates, `select:` loads unused or not found, per server and per query term);
  incremental and time-bounded over the transcripts.

Exit codes everywhere: **0** clean, **1** findings or a refused write (nothing written), **2** could
not look. A check that could not read its input never reports clean.

## Use

Put an `mcp-catalog.toml` at the repository root:

```toml
catalog = "catalog.yaml"
baseline = "catalog.baseline"
hooks = ["hooks/*.py"]
charters = "agents/MANIFEST.json"

[vars]
tools_root = "{repo_root}/tools"
```

Then:

```console
mcp-catalog check                    # the repository's own files
mcp-catalog check --live             # plus this machine's client configs
mcp-catalog render --client claude_code --server notes
mcp-catalog render-gateway --server notes
mcp-catalog usage --projects ~/.claude/projects --days 30 --cache usage-cache.json
mcp-catalog usage --projects ~/.claude/projects --days 30 --toolsearch --toolsearch-cache ts-cache.json --toolsearch-budget 120
```

`examples/` is a complete worked repository (made-up servers) with the golden renders committed;
the package's tests render it and compare byte for byte, and run `check` on it expecting exit 0.

As a library, `mcp_catalog.cli.main(argv, root=..., probe=..., extra=...)` takes an injected MCP
probe (`(argv, cwd) -> set of served tool names`) and extra checks, so a repository can keep its
own launcher and its own private checks and reuse the rest. See `docs/design.md`.

## Install

No package index upload: pin a release tag of this package. The source sits in a subdirectory of
the workspace repository:

```toml
# uv
[tool.uv.sources]
mcp-catalog = { git = "https://github.com/mjdevaccount/groundwork", tag = "mcp-catalog-v0.1.0", subdirectory = "packages/mcp-catalog" }
```

```text
# pip / PEP 508
mcp-catalog @ git+https://github.com/mjdevaccount/groundwork@mcp-catalog-v0.1.0#subdirectory=packages/mcp-catalog
```

Python 3.12+. Depends on PyYAML and jsonschema only.
