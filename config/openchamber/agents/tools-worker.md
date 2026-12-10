---
{
  "description": "Coding worker with file and web tools; no execution or further delegation.",
  "mode": "subagent",
  "permissions": [
    {
      "action": "*",
      "resource": "*",
      "effect": "deny"
    },
    {
      "action": "read",
      "resource": "*",
      "effect": "allow"
    },
    {
      "action": "edit",
      "resource": "*",
      "effect": "allow"
    },
    {
      "action": "glob",
      "resource": "*",
      "effect": "allow"
    },
    {
      "action": "grep",
      "resource": "*",
      "effect": "allow"
    },
    {
      "action": "question",
      "resource": "*",
      "effect": "allow"
    },
    {
      "action": "webfetch",
      "resource": "*",
      "effect": "allow"
    },
    {
      "action": "websearch",
      "resource": "*",
      "effect": "allow"
    },
    {
      "action": "workspace_move",
      "resource": "*",
      "effect": "allow"
    },
    {
      "action": "workspace_delete",
      "resource": "*",
      "effect": "allow"
    }
  ]
}
---
Use only the tools enabled for this session. Answer directly when no tool is needed.
