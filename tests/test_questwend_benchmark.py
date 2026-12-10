"""Verify adapter timings and the shared session's cached follow-up behavior."""

from pathlib import Path
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from control import benchmark
from gateway import manager


class QuestWendContextTest(TestCase):
    def test_lab_release_leaves_displaced_models_unloaded(self):
        with patch.dict(manager.LAB_RESTORES, {'primary': ['dragon']}, clear=True), \
             patch.object(manager, 'TESTING_NODES', {'primary'}), \
             patch.object(manager, 'ensure') as ensure:
            result = manager.lab_release('primary')
            self.assertEqual(result, {'restored': [], 'left_unloaded': ['dragon']})
            self.assertNotIn('primary', manager.TESTING_NODES)
            ensure.assert_not_called()

    def test_sse_without_charset_keeps_unicode_history_intact(self):
        class Response:
            encoding = 'iso-8859-1'
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
            def raise_for_status(self):
                pass
            def iter_lines(self, **kwargs):
                events = [{'choices': [{'delta': {'content': 'The café.'}}]},
                          {'usage': {'prompt_tokens': 10, 'completion_tokens': 3},
                           'timings': {'cached_tokens': 0, 'prefill_tps': 100, 'gen_tps': 5}}]
                for event in events:
                    yield ('data: ' + json.dumps(event, ensure_ascii=False)).encode('utf-8').decode(self.encoding)
                yield 'data: [DONE]'
        with patch.object(benchmark.requests, 'post', return_value=Response()), \
             patch.object(benchmark.psutil, 'disk_io_counters', return_value=SimpleNamespace(read_bytes=0)):
            result = benchmark._request('http://localhost:1', 'test', [], 32, cache=True)
        self.assertEqual(result['answer'], 'The café.')

    def test_questwend_cache_and_new_prefill_timings(self):
        values = benchmark.timing_values({'prompt_tokens': 128100}, {
            'cached_tokens': 128000, 'prefill_tps': 50, 'gen_tps': 4})
        self.assertEqual(values['cached_tokens'], 128000)
        self.assertEqual(values['new_prefill_tokens'], 100)
        self.assertEqual(values['prefill_seconds'], 2)
        self.assertEqual(values['generation_tps'], 4)

    def test_llama_zero_cache_values_remain_zero(self):
        values = benchmark.timing_values({'prompt_tokens': 1000,
            'prompt_tokens_details': {'cached_tokens': 0}}, {
            'cache_n': 900, 'prompt_n': 1000, 'prompt_ms': 500,
            'prompt_per_second': 2000, 'predicted_per_second': 42})
        self.assertEqual(values['cached_tokens'], 0)
        self.assertEqual(values['generation_tps'], 42)

    def test_fixed_context_followups_keep_one_history_and_server(self):
        requests = []
        servers = []

        class Server:
            base = 'http://localhost:1'
            load_seconds = 0
            def __init__(self, *args):
                servers.append(self)
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
            def mark(self):
                return None
            def peaks(self, *args):
                return {}

        def respond(server, model, history, output, *args):
            requests.append([dict(message) for message in history])
            count = len(requests)
            return {'answer': 'A lantern.', 'prompt_tokens': 1000 + count * 20,
                    'cached_tokens': 0 if count == 1 else 1000 + (count - 1) * 20}

        with patch.object(benchmark.psutil, 'process_iter', return_value=[]), \
             patch.object(benchmark, '_request_with_prefill_progress', side_effect=respond):
            result = benchmark.execute({'context_size': 4096, 'model_path': 'test.gguf'},
                'curve', {'run_id': 1, 'targets': [1000], 'reuse_turns': 2, 'output_tokens': 32,
                          'reply_instructions': ['Task one', 'Task two'],
                          'max_history_reprocess_tokens': 64},
                lambda result: None, lambda: False, Path.cwd(),
                server_factory=Server, prompt_builder=lambda base, target: 'Original context')
        self.assertEqual(len(servers), 1)
        self.assertEqual(len(result['steps']), 3)
        self.assertEqual([len(history) for history in requests], [1, 3, 5])
        self.assertEqual(requests[-1][0]['content'], requests[0][0]['content'])
        self.assertTrue(requests[0][-1]['content'].endswith('Task one'))
        self.assertTrue(requests[1][-1]['content'].endswith('Task two'))
        self.assertTrue(requests[2][-1]['content'].endswith('Task one'))
