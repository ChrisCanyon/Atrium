# Dashboard prefill progress

Loaded chat model cards show prefill activity while the runtime processes a
prompt. This is separate from the existing generation token-rate graph.

For a supported QuestWend runtime, the card reports processed/new prompt tokens,
percentage, cached tokens, and prefill tokens per second. Cached tokens are not
counted as new work. The bar starts at zero after the request log appears and
disappears when generation starts, the request completes, or the runtime logs
an error. QuestWend normally emits progress approximately every ten seconds;
the dashboard's existing polling adds a few seconds of delay. No changes to
inference requests or native model settings are required.

For llama.cpp, progress is matched by slot and task ID. The probe uses runtime
slot counters and scalar progress logs. When an exact prompt target is available,
the bar measures uncached work. When only the runtime's rounded whole-prompt
percentage is available, the card labels it as including cache and does not
invent a token denominator. Without a reported percentage, the bar is
indeterminate and shows the known counts. Parallel slots have separate bars.

The model and slot objects in `/api/overview` carry an optional `prefill` object:

```json
{
  "processed_tokens": 2048,
  "total_tokens": 8192,
  "cached_tokens": 64000,
  "fraction": 0.25,
  "scope": "uncached",
  "tps": 55.5,
  "sample_age_seconds": 2.0,
  "stale": false
}
```

`total_tokens` and `fraction` may be null. Scope `prompt` means the percentage
includes reused context; `processed_tokens` still counts newly processed tokens.
Samples older than fifteen seconds retain their last counts, suppress the live
rate, and display a waiting message. Offline/stale node observations hide progress.
No prompts or generated text are included in this telemetry.
