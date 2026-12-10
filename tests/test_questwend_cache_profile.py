"""A Q8 setting must reach the binary, or fail before it can silently use F16."""
import json
from pathlib import Path
import tempfile
from unittest import TestCase

from control.questwend_benchmark import QuestWendServer
from gateway import questwend_profile


class QuestWendCacheProfileTests(TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        runtime = self.root / 'runtime/qw-server.exe'
        runtime.parent.mkdir()
        runtime.touch()
        (self.root / 'model.gguf').touch()
        self.settings = {
            'runtime_kind': 'questwend', 'runtime_path': 'runtime/qw-server.exe',
            'model_path': 'model.gguf', 'served_model_id': 'A real model',
            'parallel': 1, 'context_size': 4096, 'kv_cache_type': 'f16',
            'host': '127.0.0.1', 'port': 8412,
            'runtime_options': {'vram_budget': '21G', 'expert_ram_cache': '22G',
                'ngram_cache_mib': 256, 'cuda_runtime_path': 'cuda'},
        }

    def benchmark_command(self):
        return QuestWendServer(self.settings, 4096, 1, self.root,
            lambda: False, self.root / 'test.log').command()

    def test_legacy_f16_keeps_existing_launch_contract(self):
        self.assertNotIn('--kv-cache-type', questwend_profile.command(self.settings, self.root))
        self.assertNotIn('--kv-cache-type', self.benchmark_command())

    def test_q8_cannot_silently_fall_back_to_old_runtime(self):
        self.settings['kv_cache_type'] = 'q8_0'
        for launch in (lambda: questwend_profile.command(self.settings, self.root), self.benchmark_command):
            with self.assertRaisesRegex(ValueError, 'advertise Q8'):
                launch()

    def test_supported_q8_reaches_both_launch_paths(self):
        self.settings['kv_cache_type'] = 'q8_0'
        (self.root / 'runtime/capabilities.json').write_text(json.dumps({'kv_cache_types': ['f16', 'q8_0']}))
        for command in (questwend_profile.command(self.settings, self.root), self.benchmark_command()):
            self.assertEqual(command.count('--kv-cache-type'), 1)
            self.assertEqual(command[command.index('--kv-cache-type') + 1], 'q8_0')

    def test_other_cache_quantization_is_rejected(self):
        self.settings['kv_cache_type'] = 'q4_0'
        for launch in (lambda: questwend_profile.command(self.settings, self.root), self.benchmark_command):
            with self.assertRaisesRegex(ValueError, 'f16 or q8_0'):
                launch()
