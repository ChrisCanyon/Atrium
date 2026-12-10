"""QuestWend launcher adapter for the shared cached-context benchmark suite.

Only the launch command, CUDA dependency path and progress source differ.
History construction, timing normalization, cache checks and sampling stay in
control.benchmark. The caller supplies its prompt builder and records options.
"""

import re
from pathlib import Path

from .benchmark import Server
from gateway.questwend_profile import cache_arguments


class QuestWendServer(Server):
    def command(self):
        if self.slots != 1:
            raise ValueError('QuestWend context tests currently support one active session')
        runtime = (self.root / self.settings['runtime_path']).resolve()
        model = (self.root / self.settings['model_path']).resolve()
        for asset in (runtime, model):
            if not asset.is_relative_to(self.root) or not asset.is_file():
                raise ValueError('QuestWend benchmark assets must exist inside the node repository')
        command = [str(runtime), '-m', str(model), '--host', '127.0.0.1',
                   '--port', str(self.port), '--n-ctx', str(self.context),
                   '--no-mmproj', '--reasoning', 'off', '--time-slice', '0',
                   '--vram-budget', self.settings.get('vram_budget', '21G'),
                   '--experts', 'ssd', '--ngram', 'disk', '--ngram-cache',
                   str(self.settings.get('ngram_cache_mib', 4096)),
                   '--cache-profile', str(self.log.with_suffix('.unused-expert-profile'))]
        if self.settings.get('ssd_direct'):
            command.append('--ssd-direct')
        if self.settings.get('rpc'):
            if not self.settings.get('weight_index') or not self.settings.get('gpu_split'):
                raise ValueError('RPC tests need an explicit split and local weight index')
            command += ['--rpc', self.settings['rpc'], '--gpus', self.settings.get('devices', '0,1,2'),
                        '--gpu-split', self.settings['gpu_split']]
        if self.settings.get('prefetch_profile'):
            command[command.index('--cache-profile') + 1] = self.settings['prefetch_profile']
        return command + cache_arguments(self.settings, self.root)

    def environment(self, command):
        environment = super().environment(command)
        environment['QW_CUDA_BACKEND'] = str(Path(command[0]).parent / 'ggml-cuda.dll')
        if self.settings.get('cuda_runtime_path'):
            environment['PATH'] = self.settings['cuda_runtime_path'] + ';' + environment['PATH']
        environment['OMP_NUM_THREADS'] = str(self.settings.get('threads', 8))
        environment['QWEN_PROF_DC'] = '1'
        if self.settings.get('rpc'):
            environment['QW_RPC_WEIGHT_INDEX'] = self.settings['weight_index']
            environment['QW_RPC_MODEL_ROOT'] = str(self.root)
            environment['GGML_RPC_WEIGHT_HASH_MIN_BYTES'] = '65536'
        if self.settings.get('routing_profile_directory'):
            directory = Path(self.settings['routing_profile_directory'])
            directory.mkdir(parents=True, exist_ok=True)
            environment['QWEN_ROUTING_PROFILE_DIR'] = str(directory)
        return environment

    def prefill_progress(self):
        try:
            with self.log.open('rb') as source:
                source.seek(max(0, self.log.stat().st_size - 16000))
                text = source.read().decode('utf-8', errors='replace')
            # Do not report an earlier turn's progress after its completion.
            text = text[text.rfind('recv:'):] if 'recv:' in text else text
            matches = re.findall(r'prefill (\d+)/(\d+)', text)
            return int(matches[-1][0]) if matches else None
        except OSError:
            return None
