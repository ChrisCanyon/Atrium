<img src="web/atrium-mark.svg" width="56" alt="" align="left">

# Atrium

A local inference gateway and dashboard for models sharing limited compute. Applications request stable aliases; the gateway resolves the configured node, queues requests, loads or unloads services, and reports progress. Moving an alias between configured nodes does not require changing its consumers.

Core includes chat and media routing, named client keys, resource admission, lifecycle, fit/throughput benchmarks and a dashboard. Weights, runtimes, machine profiles and application workflows are installed separately. This is a Windows-first project tested on a small number of machines, not a guarantee that every model, backend or device works.

See the [step-by-step install guide](docs/install.md) and [usage reference](docs/usage.md).

## First installation

Prerequisites: Windows, Git and Python 3.12+. Install the driver/runtime required by your chosen backend separately. Node.js is required only for optional OpenChamber; SSH is required only for a remote node.

See the [step-by-step install guide](docs/install.md) for the full sequence, runtime downloads and port settings.

```powershell
./scripts/setup-python.ps1
./.venv-cluster/Scripts/python.exe ./scripts/initialize-gateway.py
```

Initialization creates ignored `config.json` with a unique local node identity and placeholder model settings. Existing configuration is never overwritten. If another installation already runs on this machine, set `service_ports` in `config.json` before starting anything ([install guide](docs/install.md#4-start-the-services)). The shipped route registry is empty: a fresh clone does not start someone else's models or connect to their computers.

```powershell
./scripts/start-control.ps1
./scripts/start-gateway.ps1
./scripts/start-dashboard.ps1
```

Open `http://127.0.0.1:8020` (the start scripts print the actual URLs). Inference listens at `http://127.0.0.1:8021/v1`; the authenticated local operator service uses port 8022. Import a supported model and save settings matching its installed runtime, then test and publish an alias:

```powershell
./scripts/cluster-admin.ps1 model-import primary model.gguf
./scripts/cluster-admin.ps1 config-save primary <model-sha256> ./private/my-settings.json
./scripts/cluster-admin.ps1 benchmark-run <configuration-id> fit
./scripts/cluster-admin.ps1 benchmark-run <configuration-id> curve
./scripts/cluster-admin.ps1 publish <configuration-id> assistant
```

Angle-bracket arguments are values returned by earlier commands. A fit or speed test does not establish model quality. Measure your actual workload and occupied context. Keep [benchmark outputs](benchmarks/README.md) local.

## Applications and queues

Use the separate `client/` package for consumers. Give each application a named inference key; never distribute internal or administrator credentials.

```powershell
./scripts/cluster-admin.ps1 client-key-create my-app --output ./private/my-app.key
# connect saves a per-user setting shared by every installation; with more than one,
# set ATRIUM_URL and ATRIUM_API_KEY_FILE per shell instead.
./scripts/atrium.ps1 connect http://127.0.0.1:8021 --key-file ./private/my-app.key
./scripts/atrium.ps1 whoami
./scripts/atrium.ps1 inventory
```

Client records store SHA-256 key hashes. Protect raw keys with OS permissions. For known capacities, queues rotate between authenticated clients, FIFO within each client's backlog. Running responses are not preempted. Queue waiting is separate from the inference-stall watchdog. Model switching can evict KV; do not assume a conversation permanently owns a slot.

## Optional components

- [Second Windows node](docs/second-pc-setup.md): explicit SSH configuration and pinned starter assets.
- [OpenChamber tools](docs/openchamber-tool-presets.md): optional consumer harness and permissions.
- [Privacy controls](docs/inference-privacy.md): gateway, backend and harness logging boundaries.
- [Expert visualization](docs/expert-debug.md): opt-in diagnostics, disabled for throughput tests.
- [Native cache options](docs/llama-native-cache-options.md): bounded backend-specific settings.
- [Repository boundaries](docs/repository-boundaries.md): core, client, optional harness and private state.

Optional integrations retain their upstream licenses and notices. Models and generated assets have separate terms. LAN exposure is an explicit operator decision; loopback services are not an Internet-ready deployment.

## License

Original gateway code is [MIT licensed](LICENSE). [Third-party notices](THIRD_PARTY_NOTICES.md) distinguish separately licensed runtimes, dependencies and models. Artwork and styles belong in ignored local state; no personal raster assets are shipped.

## Development

Keep experiments in named branches/worktrees; promote reviewed, verified changes. Never commit credentials, raw prompts, machine configuration or logs.

```powershell
python -m unittest discover -s tests -p "test_*.py"
node --test tests/*.test.mjs
python scripts/check_source_truth.py
python scripts/check_public_release.py
```

See [release preparation](docs/public-release.md) for history, dependency and privacy gates. A clean checkout alone does not prove a release is safe.
