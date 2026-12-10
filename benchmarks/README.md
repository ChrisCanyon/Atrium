# Benchmarks

The gateway includes benchmark operators for fit, prefill, cached context fill, and parallel throughput. Run them through `scripts/cluster-admin.ps1` against your own saved configuration. Results describe the specific machine, runtime, quantization, prompt history and settings used; they are not model intelligence scores.

Generated measurements, full prompts, native command lines, machine identities and outputs belong in ignored `benchmarks/results/` or an operator-owned artifact directory. Do not commit raw run records. Publish a separately reviewed, anonymized report when useful.

Generic standalone tools in `scripts/benchmarks/` support context-memory sweeps,
conversation/generation curves, parallel throughput and optional QuestWend
cold-start/context-fill calibration. They require explicit installed assets and
may change isolated model processes; inspect their arguments before use. Old
machine-specific NoLiMa queues, dated report aggregators and tuning presets are
not shipped. The operator API remains the supported entry point for fit and
throughput measurements; raw historical experiments belong outside core.
