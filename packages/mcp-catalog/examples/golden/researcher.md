---
name: researcher
description: Finds and reads files, never writes them.
tools: Read, Grep, mcp__files__files_search_text, mcp__files__files_read_range, mcp__notes__notes_read_entry
# mcpServers: RENDERED from the MCP catalog (scope: agent) -- edit the catalog, never this block
mcpServers:
  - files:
      type: "stdio"
      command: "/opt/tools/files-server"
      args: ["--tools", "files_read_range,files_search_text", "--read-only", "true"]
---

Search first, read the range that answers, cite the path.
