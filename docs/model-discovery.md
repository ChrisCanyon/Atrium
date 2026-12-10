# Repeatable model configuration

A gateway alias is a deployment contract, not a model leaderboard claim. Qualify the exact runtime, weights, hardware and settings you intend to serve.

1. Import weights by digest and retain their publisher, revision and license.
2. Save an explicit runtime configuration; do not infer placement from parameter count alone.
3. Run an isolated fit check, recording load time, peak RAM/VRAM and the largest tested context.
4. Measure cold prefill, cached prompt reuse and generation separately. Record actual occupied tokens, output length, reasoning settings, slot utilization and time to first token.
5. Stop expansion at a user-chosen speed/resource boundary and preserve partial results honestly. Configuring 128K is not evidence of filling it.
6. Compare candidates on identical prompts and settings, one workload per resource group. Account for OS file-cache warming, clocks, paging and other applications.
7. Validate tool formatting and task correctness independently of speed before publishing an alias. External intelligence scores describe their measured variant, not your local quantization.

Use operator `model-import`, `config-save`, `benchmark-run`, `benchmark-status` and `publish` commands. Generated results stay in ignored installation state. A public report should contain sanitized settings and aggregate measurements, not private prompt bodies, endpoint details, native commands containing credentials or user paths.

Saved profiles and runtime snapshots provide rollback. Experimental code belongs in a separate branch/worktree; promote only the reviewed diff after relevant tests and a matched end-to-end check. Runtime/model downloads and model licenses remain the operator's responsibility.
