"""Classify native changes without treating a mixed source file as one feature."""
from pathlib import PurePosixPath

RULES = [
    ('production-build', ['cmake/ImportedBackend.cmake', 'cmake/Tests.cmake', 'cmake/Diagnostics.cmake', 'production-layout.json'],
     'Explicit production/test boundaries; diagnostics and tests are disabled by default.'),
    ('local-extension', ['core/token_pieces.cpp', 'core/token_pieces.h', 'core/runtime_state.cpp.inc'],
     'Decode-only vocabulary bytes and production prompt-state serialization; no prompt BPE or model-format parser.'),
    ('documentation', ['README.md', 'patches/README.md'], 'Current production build/scope documentation.'),
    ('reuse-upstream', ['core/chat.cpp', 'core/chat.h', 'core/tokenizer.cpp', 'core/tokenizer.h'],
     'Delegate model formatting, tokenization and parsing to the pinned llama.cpp chat helper.'),
    ('local-temporary', ['server/qwen_tool_calls.h', 'tests/tool_call_probe.cpp', 'tests/chat_template_probe.cpp'],
     'Compatibility repair and migration checks; retire the custom parser after helper integration passes.'),
    ('experiment', ['core/model.cpp', 'core/model.h', 'core/rpc_weights.h', 'server/rpc_server.cpp',
        'third_party/ggml/include/ggml-rpc.h', 'third_party/ggml/src/ggml-rpc/ggml-rpc.cpp',
        'third_party/ggml/src/ggml-rpc/indexed_weights.h'],
     'Distributed layer-window or private-RPC work; not a demonstrated production speedup.'),
    ('mixed', ['CMakeLists.txt', 'server/main.cpp', 'core/runtime.cpp', 'core/runtime.h',
        'core/expert_cache.cpp', 'core/expert_cache.h', 'core/args.cpp', 'core/args.h'],
     'Contains multiple features. Use the feature ledger and isolated patches, not a whole-file upstream PR.'),
    ('local-extension', ['core/backend_loader.h', 'core/cache_memory_budget.h', 'core/expert_admission.h',
        'core/expert_demand_trace.h', 'core/expert_install_check.h', 'core/expert_io_workers.h',
        'core/expert_readiness.h', 'core/expert_ssd_read_phase.h', 'core/expert_ssd_windows.h',
        'core/expert_weight_audit.h', 'core/gpu_lru_index.h', 'core/gpu_lru_pool_hooks.h',
        'core/host_expert_cache.h', 'core/hybrid_schedule.h', 'core/prefill_cache_policy.h',
        'core/prompt_checkpoint_memory.h', 'core/qsa_constant_inputs.h', 'core/ram_ssd_admission.h',
        'core/scheduler_timing.h', 'core/workspace_partition.h'],
     'Measured local memory/I/O integration or correctness support; replace with upstream equivalents when verified.'),
    ('local-attribution', ['third_party/caffeine/LICENSE', 'third_party/hybrimoe/LICENSE',
        'third_party/moe-infinity/LICENSE', 'core/ram_s3fifo_LICENSE.txt'],
     'Retain licenses for adapted algorithms, including code still compiled in the serving runtime.'),
    ('local-with-experimental-policy', ['core/activation_policy.h'],
     'Activation tracing is optional; the MoE-Infinity-derived scheduling policy requires separate qualification.'),
    ('experiment', ['core/ram_s3fifo_metadata.h'], 'Alternative cache policy; no production promotion assumed.'),
]

def classify(path):
    """Unknown files remain unknown so additions cannot silently enter a bucket."""
    for category, files, reason in RULES:
        if path in files:
            return {'category': category, 'reason': reason}
    if path.startswith('core/') and any(name in path for name in ('grouped_experts_', 'speculation_', 'qsa_capture_')):
        return {'category':'experiment', 'reason':'Complete-block, speculative or diagnostic experiment; preserve separately.'}
    if path.startswith('tests/'):
        name = PurePosixPath(path).name
        experimental = name.startswith(('block_', 'real_grouped_', 'rpc_', 'speculation_'))
        return {'category':'experiment' if experimental else 'validation',
                'reason':'Native regression/probe source; not a serving module.'}
    if path.startswith('third_party/ggml/src/ggml-cuda/'):
        return {'category':'local-kernel-candidate',
                'reason':'Exact CUDA optimization candidate; requires independent backend/reference checks before an upstream submission.'}
    return {'category':'unclassified', 'reason':'Requires an explicit ownership decision.'}
