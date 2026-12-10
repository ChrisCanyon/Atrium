---
{
  "description": "Media tool preset; no shell, execution, delegation or automation.",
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
      "action": "question",
      "resource": "*",
      "effect": "allow"
    },
    {
      "action": "media_*",
      "resource": "*",
      "effect": "allow"
    },
    {
      "action": "models_inventory",
      "resource": "*",
      "effect": "allow"
    }
  ]
}
---
Use only the tools enabled for this session. Answer directly when no tool is needed.
