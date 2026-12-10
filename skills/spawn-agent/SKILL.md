---
name: spawn-agent
description: Start a local LLM task in a visible OpenChamber session, or manage a bounded local worker through the Atrium gateway.
---

# Local agents through OpenChamber

OpenChamber is the default for local-model work. It keeps sessions visible in OpenChamber and on the Atrium dashboard. OpenCode supplies workspace file tools under its configured permissions; the Atrium gateway supplies inference.

Project: `C:/workspace/atrium`  
Session wrapper: `C:/workspace/atrium/scripts/openchamber-session.ps1`

First query the current gateway inventory and worker state from the project:

```powershell
./scripts/atrium.ps1 inventory
./scripts/cluster-admin.ps1 status
```

Choose a **chat** alias by its current description, context, and readiness. Do not assume that a nickname identifies a fixed model, machine, context size, or number of parallel slots. The gateway can change those behind a stable alias and loads an idle managed worker on demand. Send to OpenChamber as `atrium/<alias>`; do not select a retired direct provider from an old session.

Before starting a subagent from an existing OpenChamber session, use `models_inventory` or the CLI `status` command to inspect the parent and target aliases' current deployment, node, resource group, and whole-machine claim. Choose a target on another machine or in a compatible resource group. A target on the parent's exact deployment, its resource group, or a machine claimed exclusively by either model can deadlock or unload the parent. OpenChamber's routing guard rejects these conflicts at tool use time; do not rely on a static alias name as a placement guarantee.

Use the wrapper for a visible session. It reads local credentials without printing them:

```powershell
powershell -NoProfile -File 'C:/workspace/atrium/scripts/openchamber-session.ps1' create --dir '<project-path>' --title '<task>' --json
powershell -NoProfile -File 'C:/workspace/atrium/scripts/openchamber-session.ps1' send --session <ses_id> --dir '<project-path>' --model atrium/<alias> --agent build --prompt '<bounded task>' --wait --last-assistant --json
```

Use the wrapper's `status` and `messages` commands to inspect a session. Keep its `ses_...` ID. For long source material, place files inside the project and tell the agent what to read. Review model output and edits before accepting them. Do not put secrets in prompts or expose messages through the dashboard.

Use native OpenCode subagents only when the selected mode permits them. Inspect current gateway placement and slot availability before operator-managed parallel work; use the native serial harness for independent queued jobs.

`scripts/local-agent.py` only manages worker reservations for the bridge. Send conversations through OpenChamber.
