# Repository rules

## Ownership and tools

Atrium owns inference routing, node/model lifecycle, resource admission,
request scheduling, telemetry and the dashboard. Installed runtimes own model
execution; consuming projects and their harnesses own agent tools, skills and
conversation state. See [repository boundaries](docs/repository-boundaries.md).
Do not copy optional harness or native runtime implementations into core.

Use the `client/` package for consumer inference. Give each application its own
named key; never read or distribute internal gateway/operator key files as a
client integration. Add missing consumer capabilities to the client rather than
creating a second client implementation. Use `scripts/cluster-admin.ps1` for
operator configuration, benchmarks, publication and lifecycle. Gateway protocol
implementations and isolated protocol tests may exercise internal endpoints.

OpenChamber is optional. Its presets declare permissions; tools and model aliases
are installation-dependent. Do not assume a particular model, machine, tool mode
or agent skill is installed. Follow [setup](README.md) for a fresh gateway or
[second-PC bootstrap](docs/second-pc-setup.md) for the optional starter example.

## Experiments and promotion

Inspect `git status` and the current branch before editing. Use a named
`experiment/*` or `cleanup/*` branch in a separate worktree. Preserve existing
work; never discard another experiment to make a branch clean. Keep the release
branch limited to reviewed changes. Commit coherent steps with their tests and
record settings, workload, runtime and rollback when measuring performance.
Raw results belong in ignored local artifacts, not duplicate source snapshots.

The client submodule is its own canonical repository. Native runtime research
and optional harnesses have separate canonical repositories. A release export is
a generated publication artifact, not a second editable source of truth.

`config/source-truth.json` declares production modules, plugins and retired paths.
Update it when adding or retiring a component. Do not reintroduce extracted code
or leave alternate implementations beside the active one. Keep debug adapters
isolated; do not enable capture during throughput measurements.

Run relevant tests, `scripts/check_source_truth.py` and
`scripts/check_public_release.py`. Full release verification also runs the Python
and JavaScript suites, client packaging, fresh-install lifecycle checks and a
maintained credential scanner over every ref intended for publication. A passing
unit test or health endpoint does not establish inference readiness, performance,
model quality or broad platform support.

## Local installation and operations

Configuration, keys, weights, native runtimes, artwork, logs, benchmark outputs
and database state belong to the installation and stay ignored. Preserve them
when upgrading. In particular, retain physical resource-group mappings through
`custom/deployment-defaults.json`; generic source defaults must not make two
aliases sharing one GPU appear independent. Never replace a live database with
the empty example registry.

Inspect active requests, process ownership and worker leases before changing
services or models. Do not switch busy or externally reserved workers. Respect
explicit per-profile memory limits; do not silently add or remove a RAM waiver.
Leave models unloaded after isolated benchmarks rather than restoring aliases.
Do not reset or switch a checkout while a running service depends on its files.
Remote checks should be bounded and silent; never launch rapid SSH reconnect
loops or visible console popups.

The dashboard's Agent workspace can show current progress using
`scripts/cluster-admin.ps1 workspace-publish <report.html>`. Replace the current
canvas rather than creating a page per experiment. Use self-contained HTML;
external resources and network requests are blocked in its isolated frame.

## Disclosure and publication

Verify each remote's actual visibility; do not assume forks share visibility.
Review introduced commits, assets, PR text and all published refs for credentials,
private addresses, real hostnames, device IDs, serials, local account paths and
unsanitized operational records. Examples and tests use synthetic data. Never
print matched secrets while investigating findings. Deleting a file at HEAD does
not remove it from history. Preserve the private development archive and publish
only a separately reviewed history; do not force-rewrite or change repository
visibility as an incidental cleanup step.

Core and client use MIT. Third-party source and model weights retain their own
terms; see [third-party notices](THIRD_PARTY_NOTICES.md). Unknown upstream terms
must be resolved or the component excluded before public redistribution.
