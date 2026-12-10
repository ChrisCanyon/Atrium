# Inference content privacy

For a managed llama.cpp profile, `no_content_logging: true` disables the native
logger, removes inherited native log-file settings, and sends both OS output
streams to the null device. This includes diagnostics outside the native logger.
`--offline` uses installed assets. Normal profiles retain their existing behavior.
The privacy option is deliberately rejected by adapters that do not implement it.

The gateway forwards chat prompts, answers, reasoning, tool arguments and tool
results in memory. It does not persist those bodies or Authorization headers.
Unexpected connection failures produce a fixed operational message, without an
exception message or traceback. Responses set `Cache-Control: no-store`.

Operational metadata may include aliases, load duration, readiness, hardware use,
token counts and timings. The separate LAN bridge records named client, canonical
endpoint, status and duration, never bodies or tokens. The dashboard reads numeric
slot counters for live generation rates, including private profiles. The gateway
also retains up to 1,024 completed-reply count/duration samples in memory for five
minutes, so replies shorter than the polling interval still appear as labelled
average-rate dots. No prompt, answer, tool arguments, or request identifiers are
retained in those samples. Restarting the gateway clears them. Runtime log-derived
lifetime totals can still be unavailable with logging disabled.

This policy does not disable in-memory KV/prompt reuse, erase older artifacts,
or control storage performed by callers. OpenChamber/OpenCode, a work application,
benchmarks, browser history, OS paging and crash dumps are separate boundaries.
Use a direct inference client without content recording for work data. The local
operator benchmark API intentionally saves synthetic benchmark inputs/results;
it is not the work inference path. Never send work content through benchmark jobs.

The LAN HTTP bridge is not encrypted. Use an approved encrypted transport for
sensitive traffic; a bearer token authenticates the caller but does not encrypt
the request. Secondary-node inference uses the existing authenticated SSH tunnel.

Verify private profiles with synthetic canaries only: normal and streamed replies,
tool round trips, malformed requests, live process flags, and checks that deployment
logs do not grow. Do not record work request bodies to demonstrate their absence.
