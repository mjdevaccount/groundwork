"""A PreToolUse hook: deleting a note asks first. The tool name it matches is checked against the catalog."""

import json
import sys

ASK = {"mcp__notes__notes_delete_entry"}

event = json.load(sys.stdin)
if event.get("tool_name") in ASK:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask"}}))
