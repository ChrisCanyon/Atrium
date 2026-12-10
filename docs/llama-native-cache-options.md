# Native llama.cpp cache and lazy-table options

Profiles can optionally set these engine options. Defaults and existing profiles
are unchanged; there is no model-name detection in the gateway.

```json
{
  "load_mode": "none",
  "lazy_mode": "on",
  "cpu_tensor_patterns": ["per_layer_token_embd"],
  "n_cpu_moe": 10,
  "moe_cache_mib": 1024
}
```

`lazy_mode` accepts `auto`, `on`, or `off`. `moe_cache_mib` is a nonnegative integer
MiB budget for the native GPU cache of CPU-resident MoE experts. Actual support
depends on the selected runtime; save the tested runtime revision with a profile.

`cpu_tensor_patterns` accepts at most 32 simple native tensor-name patterns, using
letters, digits, underscores and periods, each starting with a letter. They are
joined into one native tensor override with CPU as the fixed target buffer.
Arbitrary command strings, buffer targets, whitespace, commas and equals signs
are rejected. An empty list adds no override.

These flags are forwarded identically by native benchmarks and the managed
launcher. Worker-preset changes clear them so one model's loader/cache settings
cannot leak into another model's preset. The launcher retains loopback binding,
existing authentication and logging policy.

With runtimes that support lazy tables, streamed ordinary weights can avoid the
whole-model mmap prefetch spike while eligible tables remain mapped on demand.
Measure on the actual runtime: this option is not a claim of zero paging, useful
context size or universal performance improvement. Stock automatic fitting may
reject explicit tensor overrides; use measured placement and record headroom.
