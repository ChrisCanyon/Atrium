"""QuestWend telemetry does not depend on llama.cpp-only slots or log formats."""
import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from cluster_probe import questwend_snapshot, probe


STARTUP = 'QuestWend server: http://127.0.0.1:8412\n'
REQUEST = '[08:10:01] req: 6497 tok, KV reuse 4096 (rewind), prefill 2401\n'
DONE = '[08:12:54] done: prefill 53 tok/s (2401 tok), gen 14.6 tok/s (734 tok)\n'


class QuestWendTelemetryTests(unittest.TestCase):
    def test_prefill_reports_progress_without_reusing_previous_generation(self):
        text = STARTUP + REQUEST + DONE + REQUEST + 'PRIVATE PROMPT\n'
        text += '  [08:13:00] prefill 2048/2401 (85%) 52 tok/s\n'
        value = questwend_snapshot(text, 2, 180224)
        self.assertEqual(value['state'], 'prefill')
        self.assertEqual(value['context_used'], 6144)
        self.assertEqual(value['prefill_tps'], 52)
        self.assertIsNone(value['dps'])
        self.assertTrue(value['slots'][0]['busy'])
        self.assertEqual(value['prefill']['processed_tokens'], 2048)
        self.assertEqual(value['prefill']['total_tokens'], 2401)
        self.assertEqual(value['prefill']['cached_tokens'], 4096)
        self.assertAlmostEqual(value['prefill']['fraction'], 2048 / 2401)
        self.assertEqual(value['slots'][0]['prefill'], value['prefill'])
        self.assertNotIn('PRIVATE', json.dumps(value))

    def test_prefill_starts_at_zero_then_keeps_old_counts_without_live_rate(self):
        value = questwend_snapshot(STARTUP + REQUEST, 1, 180224)
        self.assertEqual(value['prefill']['processed_tokens'], 0)
        self.assertEqual(value['prefill']['fraction'], 0)
        text = STARTUP + REQUEST + '[08:13:00] prefill 2048/2401 (85%) 52 tok/s\n'
        value = questwend_snapshot(text, 25, 180224)
        self.assertTrue(value['prefill']['stale'])
        self.assertIsNone(value['prefill']['tps'])
        self.assertEqual(value['prefill']['processed_tokens'], 2048)

    def test_prefill_disappears_on_generation_finish_abort_and_next_request(self):
        prefix = STARTUP + REQUEST + '[08:13:00] prefill 2048/2401 (85%) 52 tok/s\n'
        for ending in ('[08:13:10] gen 4 tok, 12 tok/s', DONE,
                       '[08:13:10] stream error: disconnected'):
            value = questwend_snapshot(prefix + ending, 1, 180224)
            self.assertIsNone(value['prefill'])
            self.assertIsNone(value['slots'][0]['prefill'])
        value = questwend_snapshot(prefix + DONE + REQUEST, 1, 180224)
        self.assertEqual(value['prefill']['processed_tokens'], 0)

    def test_live_generation_and_recent_completed_rate(self):
        text = STARTUP + REQUEST + DONE + REQUEST + '  [08:13:10] gen 122 tok, 12.1 tok/s\n'
        value = questwend_snapshot(text, 5, 180224)
        self.assertEqual(value['state'], 'generating')
        self.assertEqual(value['dps'], 12.1)
        self.assertEqual(value['context_used'], 6619)
        self.assertEqual(value['slots'][0]['generated_tokens'], 122)
        self.assertEqual(value['slots'][0]['recent_average_tps'], 14.6)
        self.assertIsNone(questwend_snapshot(text, 20, 180224)['dps'])

    def test_idle_preserves_context_and_average_without_showing_old_rate_as_live(self):
        value = questwend_snapshot(STARTUP + REQUEST + DONE, 90, 180224)
        self.assertEqual(value['state'], 'idle')
        self.assertIsNone(value['dps'])
        self.assertFalse(value['slots'][0]['busy'])
        self.assertEqual(value['context_used'], 7231)
        self.assertEqual(value['slots'][0]['recent_average_tps'], 14.6)

    def test_abort_startup_and_missing_logs(self):
        value = questwend_snapshot(STARTUP + REQUEST + '[08:13:00] client gone during prefill (4096/6497), aborting', 1, 180224)
        self.assertEqual(value['state'], 'idle')
        self.assertFalse(value['slots'][0]['busy'])
        self.assertEqual(questwend_snapshot(STARTUP, 1, 180224)['state'], 'idle')
        self.assertEqual(questwend_snapshot('', None, 180224)['state'], 'unknown')

    def test_restart_discards_previous_process_average(self):
        value = questwend_snapshot(STARTUP + REQUEST + DONE + STARTUP, 1, 180224)
        self.assertIsNone(value['slots'][0]['recent_average_tps'])
        self.assertIsNone(value['context_used'])

    def test_probe_uses_saved_context_and_never_calls_unsupported_slots(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            worker = {'port': 8412, 'runtime_kind': 'questwend', 'context_size': 180224, 'reasoning_budget': -1}
            (root / 'config.json').write_text(json.dumps(worker))
            (root / 'model.pid').write_text('123')
            (root / 'model.log').write_text(STARTUP + REQUEST + '  [08:13:10] gen 122 tok, 12.1 tok/s\n')
            inventory = {'node_id': 'node-3090', 'observed_at': 'now', 'cpu': {}, 'ram': {}, 'gpus': [], 'errors': [],
                'deployments': [{'process_running': True, 'deployment_id': 'treant-model', 'node_id': 'node-3090',
                    'config_file': 'config.json', 'pid_file': 'model.pid', 'log_file': 'model.log'}]}
            process = SimpleNamespace(pid=123, cmdline=lambda: ['qw-server.exe', '--n-ctx', '180224'],
                                      create_time=lambda: time.time() - 60)
            def runtime_api(config, path, timeout):
                self.assertEqual(path, '/v1/models')
                return {'data': [{'id': 'Flash Next'}]}
            with patch('cluster_probe.collect_inventory', return_value=inventory), \
                    patch('cluster_probe.image_service_process', return_value={}), \
                    patch('cluster_probe.subprocess.run', return_value=SimpleNamespace(stdout='')), \
                    patch('cluster_probe.psutil.Process', return_value=process), \
                    patch('cluster_probe.api', side_effect=runtime_api):
                value = probe(root, 'config.json')['deployments'][0]
            self.assertTrue(value['healthy'])
            self.assertEqual(value['configured_context'], 180224)
            self.assertEqual(value['reasoning_budget'], -1)
            self.assertEqual(value['dps'], 12.1)
            self.assertNotIn('error', value)


if __name__ == '__main__':
    unittest.main()
