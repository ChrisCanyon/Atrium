# Security scope

Atrium is a local operator tool, not a hardened multi-tenant hosting service.
Its supported default binds the gateway, operator API and dashboard to loopback.
The dashboard can perform privileged local lifecycle operations; do not expose
it or the operator API directly to an untrusted network.

Issue a separate named inference key to each application. Keep administrator,
backend and internal gateway keys private. Bearer authentication over HTTP does
not encrypt traffic. A remote client needs an appropriate protected transport
and explicit network access controls. Use verified SSH host keys for nodes.

An operator-authorized runtime profile can start an executable on its node.
Only import profiles and plugins you trust. Model assets, executable runtimes,
optional harnesses and their dependencies have their own trust boundaries.
The gateway cannot prevent a consumer harness from writing conversation history.
See [inference privacy](docs/inference-privacy.md).

The release checks detect selected disclosures and known credential patterns;
they do not prove absence of vulnerabilities. Native runtime experiments are
not bundled in the MIT core distribution. Downloaded models and runtime binaries
must be verified and licensed independently.

Do not include real keys, prompts, mail, private endpoints or crash dumps in public
issues. Use private vulnerability reporting if enabled on the repository, or
arrange a private channel with the maintainer before sharing sensitive evidence.
