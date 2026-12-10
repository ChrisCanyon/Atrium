# Using Atrium

This covers day-to-day operation after [installation](install.md). Operator
commands run through `./scripts/cluster-admin.ps1` and return JSON, so scripts
and local agents can use them too. Application commands run through the
`atrium` client CLI, or `./scripts/atrium.ps1` from this repository.

## Aliases and deployments

A **deployment** is one model server on one node: its capability (chat, vision,
speech, transcription or image), loopback endpoint, resource group, model ID and
launch profile. An **alias** is the stable name applications request; it points
to one or more deployments of the same capability. Renaming or repointing an
alias changes what every application gets, without changing the applications.

`config/model-routes.json` seeds the registry on first start. After that, the
SQLite database `state/control.sqlite3` is authoritative, and migration backups
are kept under `state/migration-backup/`.

```powershell
./scripts/cluster-admin.ps1 aliases
./scripts/cluster-admin.ps1 alias-show my-chat
./scripts/cluster-admin.ps1 alias-set my-chat ./changes.json   # only the changed fields
./scripts/cluster-admin.ps1 alias-delete my-chat                # keeps the deployment
./scripts/cluster-admin.ps1 load my-chat
./scripts/cluster-admin.ps1 unload my-chat
```

An alias's **minimum context** is its promise to applications; the
deployment's configured context is what the server currently offers. Aliases
can also carry a description, an output limit, a default thinking budget and a
measured speed range, which `inventory` and the dashboard show.

## Application keys and queues

Issue one key per application and never share the gateway's internal or admin
keys with applications.

```powershell
./scripts/cluster-admin.ps1 client-key-create my-app --output ./private/my-app.key
./scripts/cluster-admin.ps1 clients
./scripts/cluster-admin.ps1 client-key-revoke my-app
```

A key is 32 random bytes, written only to the chosen file. The database stores
its SHA-256 hash, the client name, the creation time and the revocation state.
Revocation affects the next request; a response already running finishes.

Queues have no gateway time limit. Requests rotate round robin between
authenticated clients and are first in, first out within one client. A running
response is never preempted, and waiting for a slot does not count toward the
five-minute stall watchdog. Applications can set their own timeouts.

## Chat Lab

Open `http://127.0.0.1:8020/chat-lab` to import a GGUF from either node or
download one over HTTPS. Importing hashes the file and reads its metadata. The
editor sets context per slot, slot count, KV cache types, GPU layers, MoE
expert placement and other llama.cpp options, and keeps every tested version.

- **fit** starts at the model's maximum context and bisects until the largest
  fit and smallest failure are within 8,192 tokens.
- **curve**, **full** and **parallel** measure prefill and generation speed with
  a growing cached conversation or several active slots.
- **publish** creates or updates the deployment and alias from a saved
  configuration. It does not require a passing benchmark; run `fit` first
  where the machine allows it.

```powershell
./scripts/cluster-admin.ps1 model-files --node primary
./scripts/cluster-admin.ps1 model-import primary Model-Q4_K_M.gguf
./scripts/cluster-admin.ps1 config-save primary <sha256> ./settings.json
./scripts/cluster-admin.ps1 benchmark-run <configuration-id> fit
./scripts/cluster-admin.ps1 benchmark-status <run-id>
./scripts/cluster-admin.ps1 publish <configuration-id> my-chat --minimum-context 32768
```

Benchmarks reserve their machine and refuse to interrupt busy or unowned models.
Inspect the job's lifecycle policy before running it; isolated performance work
should leave models unloaded and must not automatically restore other aliases.

Profile fields beyond the basics include trained multi-token prediction
(`spec_type: "draft-mtp"`, `spec_draft_n_max` 1 to 16), `reasoning_budget`
(`-1` unlimited, `0` off), `mmproj_offload`, `batch_size` and `ubatch_size`, and
the options in [llama-native-cache-options.md](llama-native-cache-options.md),
such as `cpu_tensor_patterns` for keeping selected tensors on the CPU.

## Resources and coexistence

Each deployment belongs to a resource group, such as one GPU. Loading a model
evicts an idle model in the same group and refuses to interrupt an active one.
Different groups on one PC still share system RAM. Before a second model
starts, the gateway checks available RAM against the target's recorded budget
plus a 2 GiB operating-system floor, and checks for the VRAM budget plus 512 MiB.

```powershell
./scripts/cluster-admin.ps1 resources <deployment> --ram-required-mb <measured-peak>
./scripts/cluster-admin.ps1 test-profile <deployment> <profile>
```

`test-profile` runs a short isolated trial and samples RAM, CPU and GPU use.
Treat that as a lower bound and measure a representative workload before
relying on tight coexistence.

## Image, vision and speech

```powershell
atrium describe-image ./scene.png
atrium read-image ./letter.jpg
atrium speak 'Welcome to the village.' ./welcome.wav
atrium transcribe ./dialogue.m4a
atrium image-quick 'a blue potion' ./quick.png
atrium image-detailed 'a blue potion' ./detailed.png
```

Each command looks up its default alias in the live registry and accepts
`--alias`. `transcribe` takes WAV, MP3 or M4A up to 25 MiB and 10 minutes.
Direct clients can call `/v1/chat/completions` (including images),
`/v1/audio/speech`, `/v1/audio/transcriptions` and `/v1/images/generations` with
an alias as `model`. Service launch profiles live in `config/service-profiles/`.
`./scripts/setup-media-services.ps1` installs the speech packages and the
vision and transcription assets.

Image Lab (`/image-lab`) runs warm square-size sweeps for an image alias and
saves the images and exact profile snapshot with each run. Studio
(`/image-lab/studio`) generates and edits images.

## OpenCode and OpenChamber

The client offers two OpenCode paths on the application's machine.
`open_session()` is a text session with selected local file tools.
`open_raw_session()` starts an application-owned OpenCode server with its own
agents, plugins and tools; the client only adds the gateway provider and alias.
The gateway does not persist conversation history; loaded runtimes may retain
in-memory prompt/KV caches. `./scripts/setup-openchamber.ps1` and
`./scripts/start-openchamber.ps1` install and run OpenChamber against the
gateway, using the alias marked default for new sessions.

## Starting at logon

`./scripts/start-atrium.ps1` starts the control service, gateway, dashboard
and OpenChamber without loading a model. `./scripts/install-startup.ps1`
registers it as the current user's logon task; run it again if the repository
moves. `./scripts/cluster-admin.ps1 status` lists loaded models, active requests
and pending activations.
