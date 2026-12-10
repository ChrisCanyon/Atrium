# Second PC setup

The secondary PC runs llama.cpp on loopback. The controller reaches it over an authenticated SSH tunnel and uses the gateway route registry for aliases, context, and load control. On the controller, `scripts/package-second-pc.py` creates a minimal bootstrap ZIP under ignored `handoff/` when a fresh copy is needed.

On a fresh Windows secondary, from this repository:

```powershell
./scripts/setup-python.ps1 -SkipClient
./scripts/initialize-node.ps1 -ProbeOnly
./scripts/install-node-assets.ps1
./scripts/install-node-assets.ps1 -VerifyOnly
./scripts/initialize-node.ps1
./scripts/start-model.ps1 -ConfigFile state/node-config.json
./.venv-cluster/Scripts/python.exe node_inventory.py . state/node-config.json
```

Keep the generated `state/node-config.json`, node ID, API key, and model files on that machine. The model API binds to `127.0.0.1`. Set up SSH with a verified host key and copy the secondary API key privately to the controller's `state/remote-starter-api-key.txt`. The controller's `state/cluster-observer-config.json` identifies the remote host, account, key path, and remote config path. Do not commit either machine's `state/` directory.

On the controller, inspect `./scripts/atrium.ps1 inventory` and `./scripts/cluster-admin.ps1 doctor`. The control service imports `config/model-routes.json` into `state/control.sqlite3` on first start; later dashboard edits use SQLite. A secondary deployment's `base_url` is the controller's local tunnel endpoint; `remote_port` is its llama.cpp port on the secondary. The worker bridge opens its tunnel when needed. Register any additional CPU, GPU, or image service with its own port, resource group, and measured RAM requirement.

The setup scripts are for a fresh machine. On an already running secondary, use the Models page or CLI to manage aliases and profiles instead of rerunning bootstrap.


## Optional packages

The default Python setup installs only gateway and telemetry dependencies. For speech helpers, install `requirements-media.txt`; for GGUF tensor-index/RPC cache preparation, install `requirements-rpc.txt`. Installing either is explicit and does not load a model. Model weights and backend runtimes remain separate assets.
