# Upstream chat integration

Compatible native backends can delegate Jinja prompt rendering, prompt tokenization and
incremental response parsing to pinned llama.cpp APIs. Its inference graph,
expert scheduler, CUDA libraries, weights, context and cache settings are unchanged.
The metadata helper runs as a local child process, avoiding mixed ggml DLL ABIs.
It loads vocabulary only; it never evaluates the model or allocates GPU weights.

## Dependencies and local policy

- `dependency.json`: llama.cpp b11539 commit, with one small parser fix listed
  in `patches.json`. The pristine dependency remains separate from the verified
  derived build tree. The fix allows optional Qwen XML arguments before or
  between required arguments; no parser implementation is copied into our code.
- `schema-dependency.json`: unmodified json-schema-validator 2.4.0, MIT,
  JSON Schema Draft 7. A sampling grammar is not used as a schema validator.
- `completion_guard.h`: our dispatch policy around the upstream result. Strict
  PEG parsing must consume the response except trailing whitespace. A stopped
  response needs final text or a completed call. Every call must be declared,
  satisfy its schema and obey tool-choice/parallel controls. One invalid call
  rejects the whole batch. Defaults are not applied to tool arguments.
- `questwend_bridge.h`: local Windows pipe/process transport and context lifetime.
  Streaming content/reasoning use upstream parsing; tool calls are withheld until
  final validation. Disconnects release their parser contexts. Helper failure
  makes health and subsequent requests return 503; reload the runtime to recover.

No syntax repair is attempted in this path. Malformed model output is an
explicit error, never a successful empty answer or partially dispatched batch.
Reasoning-only output cut by a token limit remains a length-limited completion.

## Build and rollback

```powershell
python integrations/llama-chat/build.py --source path/to/llama.cpp
python integrations/llama-chat/verify_completion.py --model path/to/Flash-Next-first-shard.gguf --output-directory runtime/chat-helper-check
```

The build archives the pinned commit, checks every source file, verifies the
schema archive checksum, and verifies the derived tree against the declared patch
hashes. It rejects modified or injected dependency files. Build output and source
receipts are under `runtime/builds/llama-chat`.

An independently installed compatible backend can use this helper beside its server. Never replace a running binary. The helper path override is operator-only. Backend-specific build tooling and qualification reports are maintained separately; this directory does not declare any model active on a fresh installation.

## JSONL protocol 1

One UTF-8 JSON object per line; stdout is protocol output and stderr is diagnostic
logging. Every request includes `protocol: 1` and `operation`.

| Operation | Input | Result |
| --- | --- | --- |
| capabilities | none | Pinned commit, EOG token IDs, strict completion support and limits. |
| tokenize | text, optional parse_special | Token IDs, without an automatically added BOS. |
| prepare | request with messages, tools, enable_thinking, parallel_tool_calls, tool_choice, chat_template_kwargs | Prompt, token IDs, generation boundary, parser context and upstream stop metadata. |
| feed | context, output chunk | Current upstream message; partial calls must never dispatch. |
| parse | context, final output chunk, optional finish_reason | Validated final message; consumes the context even on validation failure. |
| forget | context | Releases cancelled transient parser state. |

`tool_choice` supports auto, none, required and a named function object. Named
selection uses upstream required-tool handling with only the selected definition.
`parse(validate=false)` is a local diagnostic escape hatch; the native server
never exposes or uses it. Each prepare must include the complete conversation.
This helper does not persist sessions or compact history.

Limits: eight parser contexts, 16 MiB request/output accumulation, Windows native
transport. This candidate rejects image input explicitly; Treant was text-only
before this integration. Other aliases retain their existing vision support.
Draft-2020 schema features and external reference fetching are not supported.
The helper is trusted local infrastructure, not a public network service.

## Verification

`verification.json` is a historical operator attestation. Its raw measurements
and fault-injection artifacts are not distributed, so the receipt is not an
independently inspectable qualification of this source revision. It does not
establish current throughput or model quality.

Reproduce helper checks against your own licensed installed model using:

```powershell
python integrations/llama-chat/verify.py --help
python integrations/llama-chat/verify_completion.py --help
```

Review those tools and their pinned dependency manifests before running them.
Native integration/inference qualification requires the separately installed
compatible backend and a fresh isolated test; historical counts are not a substitute.

Personal review of the isolated parser fix: [llama.cpp #2](https://github.com/ChrisCanyon/llama.cpp/pull/2). Its new regression fails before the fix; the complete native test-chat suite passes after it.
