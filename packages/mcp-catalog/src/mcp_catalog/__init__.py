"""mcp-catalog: one declarative catalog for every MCP server and tool a Claude session can load.

The catalog (YAML, validated by the packaged JSON schema) is the one list. `render` turns it into
each client's configuration; the checks in `rules`, `agents`, `clients`, `plugins` and `gateway`
hold every other place that names a tool to it; `run.check` judges the findings against a
shrink-only `baseline`; `usage` meters what sessions actually call. `cli` is the `mcp-catalog`
command. Exit codes everywhere: 0 clean, 1 findings or a refused write, 2 could not look.
"""

from mcp_catalog.errors import EXIT_BLIND, EXIT_CLEAN, EXIT_FINDINGS, Blind, Finding, Refused

__all__ = ["EXIT_BLIND", "EXIT_CLEAN", "EXIT_FINDINGS", "Blind", "Finding", "Refused"]
