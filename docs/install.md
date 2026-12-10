# Install a single machine

This sets up one Windows PC as a complete Atrium node: the control
service, the inference gateway, and one or more llama.cpp chat models that load
on demand. A second PC is optional; see [second-pc-setup.md](second-pc-setup.md)
after this works.

## Requirements

- Windows 10 or 11 with Windows PowerShell 5.1 or PowerShell 7.
- Python 3.12 or newer from python.org, and Git.
- An NVIDIA GPU is recommended. CPU-only works but is slow.
- A llama.cpp Windows build and at least one chat model in GGUF format (see
  step 2).

Run every command from the repository root.

## 1. Clone and install

```powershell
git clone --recurse-submodules https://github.com/ChrisCanyon/Atrium.git
cd Atrium
./scripts/setup-python.ps1
```

`setup-python.ps1` creates `.venv-cluster`, installs the core requirements, and
installs the `client/` package. It initializes the client submodule if the clone
skipped it. Speech and audio services need `./scripts/setup-media-services.ps1`
later; chat does not. That optional path verifies pinned vision, voice and
transcription assets by size and SHA-256. It builds whisper-server and requires
CMake plus Visual Studio 2022 C++ build tools. Use `-VerifyOnly` to check already
installed media assets without downloading, installing packages or building.

## 2. Add the runtime and models

Download a llama.cpp build from https://github.com/ggml-org/llama.cpp/releases.
Binaries are attached to the numbered `bNNNN` releases; the release GitHub marks
"Latest" may have none. Atrium is tested with build `b11968`; newer builds
usually work.

- NVIDIA GPU: download both `llama-bNNNN-bin-win-cuda-<version>-x64.zip` and
  `cudart-llama-bin-win-cuda-<version>-x64.zip` with the same CUDA version. The
  first has no CUDA runtime DLLs; without the second, the server fails to load.
- CPU only: `llama-bNNNN-bin-win-cpu-x64.zip` is enough.

Put `llama-server.exe` and all DLLs from those zips in `runtime/`, and your GGUF
files in `models/`. Both folders are ignored by Git. For a first test, a small
instruct model is enough, for example `gemma-3-270m-it-Q4_K_M.gguf` from the
ungated `unsloth/gemma-3-270m-it-GGUF` repository on Hugging Face.

Resolved asset paths must remain inside the installation. Links to files outside
the installation are rejected; links resolving inside it are allowed. If the files
already live elsewhere on the same drive, create per-file hard links instead of
copying:

```powershell
New-Item -ItemType Directory -Force models, runtime | Out-Null
Get-ChildItem D:\llama.cpp\* -File | ForEach-Object { New-Item -ItemType HardLink -Path "runtime\$($_.Name)" -Target $_.FullName }
New-Item -ItemType HardLink -Path models\my-model.gguf -Target D:\models\my-model.gguf
```

## 3. Configure the node

Initialize a unique local configuration, then edit it for your hardware:

```powershell
./.venv-cluster/Scripts/python.exe ./scripts/initialize-gateway.py
```

`node_id` names this machine. `model_path` and `runtime_path` are relative to
the repository. `context_size`, `gpu_layers`, `n_cpu_moe` and `threads` set the
default launch; Chat Lab saves per-model settings separately, so this file only
needs to be valid. With only `config.json` present, the gateway runs as a single
primary node; no observer or secondary configuration is required.

## 4. Start the services

If another installation already runs on this machine, first give this one its
own ports by adding a `service_ports` block to its `config.json`:

```json
"service_ports": {"dashboard": 9020, "gateway": 9021, "control": 9022, "model_base": 9200}
```

Every script and service of this installation then uses those ports; omitted
entries keep their defaults (8020, 8021, 8022 and 8200). `model_base` sets where
this installation's model servers listen: saved configuration N uses port
`model_base + N` (8201, 8202, ... by default), whatever `port` its settings file
names. Starting a model on a port that something else already holds fails with
the owning PID. OpenChamber's port 3000 is not covered; run it in one
installation only.

```powershell
./scripts/start-control.ps1
./scripts/start-gateway.ps1
./scripts/cluster-admin.ps1 doctor
```

The control service and the gateway start on their ports; no model loads yet.
`doctor` reports each service and prints the URLs it checked. `dashboard` and
`openchamber` are `false` until you start those optional services.

### Stopping

Stopping the gateway leaves a loaded model running, so a restarted gateway can
reuse it without reloading. To shut everything down, unload first, then stop
the services:

```powershell
./scripts/cluster-admin.ps1 unload my-chat
./scripts/stop-dashboard.ps1
./scripts/stop-gateway.ps1
./scripts/stop-control.ps1
```

### Starting everything at logon

`./scripts/start-atrium.ps1` also requires an installed OpenChamber; it starts
these plus the dashboard and OpenChamber, and `./scripts/install-startup.ps1`
registers that launcher as a Windows logon scheduled task, which persists until
you remove it.

## 5. Import a model and publish an alias

```powershell
./scripts/cluster-admin.ps1 model-import primary my-model.gguf
./scripts/cluster-admin.ps1 config-save primary <sha256> ./private/my-settings.json
./scripts/cluster-admin.ps1 benchmark-run <configuration-id> fit
./scripts/cluster-admin.ps1 publish <configuration-id> my-chat --default --description "My local chat model"
```

`model-import` takes a file name inside `models/` and prints its SHA-256.
`config-save` prints the configuration id the later commands use.

`private/my-settings.json` (ignored by Git) holds the launch settings for that
model. Start from a copy of `config/node.example.json` and set `model_path`,
`context_size`, `gpu_layers` and `threads`; the dashboard's Chat Lab page edits
the same settings. `backend` chooses where the deployment is scheduled: the
default `gpu`, or `cpu` for a model that runs entirely on the processor (use it
with `"gpu_layers": 0`). The settings' `port` is ignored; publish assigns the
model server port from `service_ports.model_base` (step 4).

The `fit` benchmark searches for an allocation that loads. It refuses to run
while any other llama.cpp server is running on the machine, including another
installation's, because that would distort the measurement. `publish` does not
require a benchmark, so on a shared machine you can publish first and check the
model with a chat request. Validate sustained inference and occupied-context
headroom separately. `publish` creates the deployment and the alias
applications use; `--minimum-context` (at most the configuration's
`context_size`) sets the smallest context the alias guarantees.

## 6. Connect an application

Create one key per application. The CLI writes the key to the file and never
prints it; `private/` is ignored by Git.

`connect` saves the URL and key path for your Windows user, shared by every
installation and every application using the client. If this machine already
has another installation or client connection, skip `connect` and set
`ATRIUM_URL` and `ATRIUM_API_KEY_FILE` in this shell instead.

```powershell
./scripts/cluster-admin.ps1 client-key-create my-app --output ./private/my-app.key
./scripts/atrium.ps1 connect http://127.0.0.1:8021 --key-file ./private/my-app.key
./scripts/atrium.ps1 inventory
'Say hello in five words.' | ./scripts/atrium.ps1 chat my-chat -
```

`ATRIUM_URL` is the gateway's base URL without `/v1`, for example
`http://127.0.0.1:9021` for a second installation on port 9021.

Other projects install the client with
`pipx install git+https://github.com/ChrisCanyon/atrium-client.git` and
use the same `connect` command. Applications can also set `ATRIUM_URL` and
`ATRIUM_API_KEY_FILE`.

The first request loads the model, which can take a minute or more. After that,
the model stays loaded until another deployment needs the same resource group
(the GPU, or the CPU for a `cpu` backend), or until you unload it.

## Troubleshooting

- **`Profile asset path escapes repo`**: a model or runtime path is a junction
  or link to outside the repository. Use hard links (step 2).
- **Empty replies**: the request's output limit is smaller than the alias's
  thinking budget. Raise `max_tokens` or lower the alias's `--thinking-budget-tokens`.
- **Very slow generation with GPU memory full**: Windows is paging VRAM into
  system memory. Lower `context_size` or move MoE experts to the CPU with
  `n_cpu_moe`; placing weights on the CPU explicitly is much faster than paging.
- **Logs**: `logs/control.stderr.log` and `logs/gateway.stderr.log`.
