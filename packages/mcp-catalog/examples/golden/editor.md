---
name: editor
description: Applies one reviewed patch.
tools: Read, Edit, mcp__files__files_write_patch
disallowedTools: mcp__notes__notes_write_entry
# mcpServers: RENDERED from the MCP catalog (scope: agent) -- edit the catalog, never this block
mcpServers:
  - files:
      type: "stdio"
      command: "/opt/tools/files-server"
      args: ["--tools", "files_write_patch", "--read-only", "false"]
---

Apply the patch you were given, nothing else.
