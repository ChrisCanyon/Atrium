# Contributing

Keep one canonical implementation per component. Gateway routing and lifecycle
belong here; consumer APIs belong in the client; optional application workflows
and native runtime research belong in their own repositories. Do not copy a
dependency implementation when its supported API can be reused.

Use a named branch and separate worktree for experiments. Record the base
revision, workload, settings and rollback. Promote a reviewed diff only after
relevant tests and a matched end-to-end check. Preserve failed evidence locally;
do not merge a mixed development branch merely to publish one feature.

Run `scripts/check_source_truth.py` and `scripts/check_public_release.py`, Python
unit tests and JavaScript tests before proposing changes. Keep tests independent
of installed models, personal profiles, live services and network credentials.
Use synthetic fixtures and ephemeral loopback ports.

Do not commit private state, model weights, native builds, raw benchmark runs,
user artwork or personal paths. Update the source-boundary manifest when moving
production modules. A cleanup must include a regression guard that prevents the
same stale files or duplicate implementations from returning.

Changes to an integration must respect its upstream license and attribution.
No upstream submission or public visibility change is implied by a local test.
Benchmarks establish only the measured workload, not intelligence or universal
performance. Separate cold load, prefill, cached generation and concurrency.
