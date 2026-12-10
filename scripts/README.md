# Scripts

The live entry points are grouped here by purpose. Retired experiments are excluded from shipped source; Git history and private operator archives preserve their records. Application-facing inference commands live in the `client/` Git submodule. The in-repo `atrium.ps1` launcher delegates those commands to that package. Run `git submodule update --init client` after cloning.

## Live agent workspace

The Activity dashboard contains one temporary HTML render slot. It reloads when published content changes; each publication replaces the previous canvas. Use it for current progress, SVG charts, small interactive reports, or embedded images. Inline JavaScript runs in an isolated frame with network access disabled.

```powershell
./scripts/cluster-admin.ps1 workspace-publish C:/path/to/current-report.html
./scripts/cluster-admin.ps1 workspace-status
./scripts/cluster-admin.ps1 workspace-clear
```

This is a local operator command. The latest canvas is stored in ignored runtime state, without an archive or model settings. Embed styles, scripts, and image data in the HTML file; external assets and network requests are blocked.

## OpenChamber workers

- `local-agent.py`: internal worker reservation and profile lifecycle helper.
- `opencode-worker.py`: reserve, load, transfer, and release configured secondary workers for an OpenChamber session.
- `remote-model-profile.py`: change the secondary's model profile through the authenticated transport.

## Services and setup

- `start-atrium.ps1`: local startup for control service, gateway, dashboard, and installed OpenChamber; does not preload model weights.
- `install-startup.ps1`: register `watch-atrium.ps1` as the current user's Windows logon task. Run it again after moving the repository.
- `watch-atrium.ps1`: keep the local services and configured LAN bridges running after login, checking every 30 seconds without preloading models. Failures are isolated per service and retried; existing listeners are never killed automatically. The task remains running without an execution time limit. Operational events rotate in `logs/startup-supervisor.log`; launcher output is in `logs/startup-*.log`. Run with `-Once` for one repair pass. Stop the `Atrium Primary` scheduled task before intentionally shutting services down for maintenance.
- `setup-openchamber.ps1`, `start-openchamber.ps1`: install the locked OpenChamber/OpenCode packages into an external data directory and start the managed server. Setup preserves an existing config and secrets.
- `atrium.ps1` / `atrium.py`: in-repo launcher for the installable client package. `inventory` lists descriptions and context contracts; `run` passes OpenAI-compatible settings to another app. Legacy status and worker lease commands remain during migration; use `cluster-admin` for operator work.
- `cluster-admin.ps1` / `cluster-admin.py`: operator CLI for model files, chat and image benchmarks, aliases, and deployment controls. Commands return JSON for local agents. `image-deployments`, `image-benchmark-run`, `image-benchmark-status`, `image-benchmark-cancel`, `image-benchmarks`, and `image-baseline` mirror the Image Lab page. `reasoning-efforts <deployment> <changes.json>` edits live effort mappings and default budgets for a chat deployment.

For a short request without OpenChamber's agent prompt, run `./scripts/atrium.ps1 chat <alias> "Hello"`. This is one turn; the CLI does not keep conversation history. Add `--thinking-budget 512` to override the alias's reasoning default for this request, `--thinking-budget 0` to request a zero-token reasoning budget, or `--thinking-budget -1` for unlimited reasoning. The gateway also accepts the same value as `thinking_budget_tokens` in each OpenAI-compatible chat request; omit it to use the alias default. `max_tokens` is a separate limit on total generated tokens, including reasoning. Use `./scripts/atrium.ps1 run --alias <alias> -- <application>` to pass `OPENAI_BASE_URL`, `OPENAI_API_KEY`, and `OPENAI_MODEL` to an application that manages its own messages or tools. The operator alias command accepts `--no-openchamber-tools` to disable OpenCode tools for one chat alias and `--openchamber-tools` to enable them again.

For a persistent NPC conversation in the CLI, run `./scripts/atrium.ps1 npc --backstory "Ruk guards the old bridge and wants a fair toll." --show-draft`. Enter adventurer lines at the prompt and type `/exit` to finish. The decision chat keeps the conversation in plain first-person English; a fresh non-thinking voice chat rewrites each decision as goblin speech. Use `--planner` and `--voice` to select different chat aliases, `--backstory-file` for longer context, `--save` for a JSON transcript, or repeated `--turn` arguments for a scripted conversation. Pass `--protect "Ruk" --protect "old bridge"` for names and phrases the voice stage must retain when they occur in a decision; a rewrite that loses one is retried, then falls back to the plain decision.
- `start-control.ps1`, `stop-control.ps1`: loopback operator control service (`python -m control`).
- `start-gateway.ps1`, `stop-gateway.ps1`: authenticated loopback alias gateway.
- `start-model.ps1`, `stop-model.ps1`: primary or named local llama.cpp process.
- `start-dashboard.ps1`, `stop-dashboard.ps1`: dashboard (`python -m dashboard`) with keyless controls from its local page.
- `setup-python.ps1`, `python-common.ps1`, `initialize-node.ps1`, `install-node-assets.ps1`, `package-second-pc.py`: installation and second-PC handoff.

## Preloaded distributed weights

The operator CLI supports `replica-manifest`, `replica-verify`, `replica-status`, `rpc-cache-plan`, `rpc-cache-prepare`, and `rpc-cache-status`. Full model files stay on each node across restarts; assigned tensors are prepared into llama.cpp's persistent RPC cache from local disk. These are advanced static-placement tools, not live migration or automatic distributed inference. They require separately installed compatible runtimes. Keep prepared cache files and integrity results in ignored local state.
