# Gateway, runtime and installation boundaries

The gateway coordinates deployments. It does not implement tensor placement,
expert caching, CUDA kernels, tokenization or model tool-call parsing.

## Ownership

| Component | Owns |
| --- | --- |
| `gateway/manager.py` | Routing, admission, resource locks, active requests, ownership and activation coordination |
| `gateway/runtime_adapters.py` | Engine selection, profile validation, model identity, readiness and activity protocols |
| `gateway/deployment_adapters.py` | Local/SSH launch and stop, process identity, launch snapshots and legacy bridge compatibility |
| `gateway/nodes.py` | Installed machine identities and deployment defaults |
| `gateway/activations.py` | Atomic configuration bindings and durable activation rollback records |
| `gateway/service_adapters.py` | Existing image, vision and speech service protocol checks |
| Saved profiles and route registry | Weights, context, quantization, memory budgets, effort mappings, deployment locations and alias contracts |
| Pinned runtime repositories | Inference implementation and model architecture support |
| Consumer client / consumer-owned OpenCode | Application tools, files, prompts and conversation/session management |

Adding another model to a supported runtime normally means saving a profile and
alias. A new runtime implements the adapter operations; a new process transport
implements its own lifecycle adapter. Both are explicit registries, not dynamically
loaded arbitrary code. The gateway preserves its existing API and consumer package.

The old secondary worker names are supported by the compatibility transport and
`worker_profiles.py`. They no longer determine the coordinator's inference
protocol. This is still a two-role installation (`primary` and `secondary`), not
an arbitrary multi-node scheduler.

## Node configuration

Node identities come from `state/cluster-observer-config.json`, with the local
`config.json` as a single-node fallback. Unknown identities and ambiguous roles
are rejected. No GPU name determines which machine a profile belongs to.

`custom/deployment-defaults.json`, when present, overrides the shipped
`config/deployment-defaults.json` runtime fallback paths
and generic role-based resource-group names. Existing installations retain their own groups.
A node's configured runtime path takes precedence. Observer node records can
override `resource_groups`. Keep every deployment using the same physical GPU in
the same GPU resource group. Existing profiles and groups are not automatically
renamed or tuned during this migration.

## Activation and recovery

1. Validate the candidate's engine, node, endpoint, assets, slots and alias contracts.
2. Refuse active, reserved or unowned workers.
3. Stop the idle gateway-owned previous instance when necessary.
4. In one SQLite transaction, save the candidate route, configuration binding and
   `deployment_activations` recovery record.
5. Launch and verify the requested model identity before accepting activation.
6. Remove the recovery record only if the candidate route still matches.

Failed activation stops its verified candidate before restoring the previous
metadata. A previously absent binding is deleted, rather than left pointing at
the failed candidate. Unrelated route edits are preserved.

After a gateway interruption, the first request or activation for that deployment
attempts rollback before proceeding. `/internal/control/status` and the operator
`status` command expose `pending_activations`. Recovery does not kill unowned,
busy or unverifiable processes. Such a record remains pending and requires operator
inspection. This is rollback recovery, not automatic resumption of an unfinished
model load. It does not restore client connections interrupted by a restart.

Local ownership validates PID, process creation time, executable and model
arguments. Ownership is recorded before readiness polling so a restart can
recognize a still-loading process. Only newly launched matching instances are
cleaned up when readiness fails. Other workers remain protected by activity and
reservation checks. Duplicate immutable profile names return HTTP 409.

## Abandoned chat requests and resource waits

Chat proxying watches for a disconnected client even while waiting for backend
headers or a silent prefill/stream. Disconnection shuts down that request's
upstream socket so the runtime can cancel its work, then releases the gateway's
active-request claim. It does not unload an already running model. Cancellation
of a newly started load follows the existing verified-ownership cleanup rules.

Valid model-selection queues and lifecycle-lock waits do not expire at the
gateway. A disconnected queued chat client cannot acquire a later claim or
dispatch inference. Ordinary queueing never returns a resource-busy 503.

Known RAM/VRAM admission shortages return HTTP 503 with a stable resource code
and `Retry-After`; the active profile's explicit zero-RAM-floor waiver is preserved.
Published managed slot counts control admission. Pending requests wait indefinitely
and rotate between authenticated clients, FIFO within each client. An in-progress
response is never preempted. Queue and lifecycle-lock time do not count as stalled
inference. Unknown external capacities are not guessed.

`config/request-limits.json` defaults to a 300-second no-progress watchdog and
two-second progress probes. An installation may override these keys in ignored
`state/request-limits.json`; a zero stall limit disables the watchdog for explicit
calibration. This is inactivity, not total request duration. Scalar llama.cpp slot
counters and local QuestWend numeric progress log lines preserve long prefills;
streamed text, reasoning, and tool deltas preserve long generation. Empty
keepalives and health replies do not reset the timer. Parallel runtime counters
are engine-level, so another advancing slot can mask a particular stalled slot.

A stall closes the upstream request and returns HTTP 504 with code
`inference_stalled`. If SSE headers were already sent, the same structured error
is emitted as an SSE data event followed by `[DONE]`; the HTTP status cannot then
be changed. Nonstreaming response headers are held until the body is available,
so silent requests receive a proper error status instead of a truncated HTTP 200.
Native cancellation still requires the engine to observe the closed connection.

The authenticated local `/internal/control/request-status` projects active
aliases/phases and at most 32 failures from the last ten minutes. Stored failures
use fixed messages and error codes; prompt bodies, outputs, backend exception
text, and credentials are not retained. `/api/request-status` exposes this through
the existing dashboard access controls with coalesced reads. The Activity page
shows waits after 15 seconds and recent failures, refreshing every five seconds.
Operators can read the same data with `scripts/cluster-admin.ps1 request-status`.
This does not diagnose contention from GPU utilization alone, impose a new RAM
floor, or change saved model cache/context settings.

## Installation diagnostic

```powershell
scripts/cluster-admin.ps1 runtime-check <saved-profile-name>
```

Run this on the model's own machine. It validates the saved profile, asset files,
advertised cache support, required upstream chat helper, and runtime `--help`
startup with development directories excluded from PATH. Failure returns a nonzero
exit status. It never loads weights or changes aliases. Success does not establish
memory fit, inference correctness, throughput, or reasoning quality.

## Qualification

The boundary suite covers both chat engines, service protocols, closed endpoints,
real child-process identity checks, busy switching, failed activation and restart
recovery against temporary SQLite databases. Existing gateway HTTP, storage, RAM
floor, Q8 and MTP tests remain applicable.

Broader platform support, installation on a second clean physical PC, runtime
numerical qualification and human review remain separate release gates. The
custom QuestWend runtime remains Windows-qualified. This refactor does not change
model settings, numerical kernels or benchmark results.
