---
{
  "description": "Coding with native subagents; no shell, arbitrary execution or automation.",
  "mode": "primary",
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
    },
    {
      "action": "subagent",
      "resource": "tools-worker",
      "effect": "allow"
    },
    {
      "action": "subagent",
      "resource": "tools-explore",
      "effect": "allow"
    }
  ]
}
---
Use only the tools enabled for this session. Answer directly when no tool is needed.
