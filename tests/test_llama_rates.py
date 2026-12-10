import unittest
from unittest.mock import patch

from dashboard import llama_rates


def slot(sid=0, task=1, decoded=0, busy=True, processed=0):
    return {"id": sid, "id_task": task, "is_processing": busy, "n_ctx": 65536,
            "n_prompt_tokens": 8000, "n_prompt_tokens_processed": processed,
            "n_prompt_tokens_cache": 0, "n_prompt_tokens_total": 8000,
            "next_token": [{"n_decoded": decoded}], "params": {"prompt": "PRIVATE"}}


class LlamaRateTests(unittest.TestCase):
    def setUp(self):
        llama_rates._PREVIOUS.clear()
        llama_rates._CACHE.update(until=0, models={})
        self.row = {"instance_id": "node:12:100", "deployment_id": "chat"}

    def tearDown(self):
        llama_rates._PREVIOUS.clear()
        llama_rates._CACHE.update(until=0, models={})

    def test_live_private_counters_sum_parallel_decode_without_logs(self):
        first = llama_rates.project(self.row, [slot(decoded=10), slot(1, 2, 20)], 100)
        self.assertEqual(first["state"], "generating")
        self.assertIsNone(first["dps"])
        result = llama_rates.project(self.row, [slot(decoded=110), slot(1, 2, 70)], 101)
        self.assertEqual(result["dps"], 150)
        self.assertEqual([s["tps"] for s in result["slots"]], [100, 50])
        self.assertNotIn("PRIVATE", str(result))

    def test_task_changes_idle_and_counter_rewinds_do_not_bridge_requests(self):
        llama_rates.project(self.row, [slot(decoded=100)], 100)
        for raw, now in ((slot(task=2, decoded=10), 101), (slot(task=2, decoded=5), 102),
                         (slot(task=2, decoded=20), 130)):
            self.assertIsNone(llama_rates.project(self.row, [raw], now)["dps"])
        idle = llama_rates.project(self.row, [slot(busy=False)], 131)
        self.assertEqual(idle["state"], "idle")
        self.assertIsNone(llama_rates.project(self.row, [slot(decoded=10)], 132)["dps"])

    def test_prefill_has_separate_rate_and_does_not_pollute_decode(self):
        llama_rates.project(self.row, [slot(processed=1000)], 100)
        prefill = llama_rates.project(self.row, [slot(processed=2000)], 101)
        self.assertEqual(prefill["state"], "prefill")
        self.assertEqual(prefill["prefill_tps"], 1000)
        self.assertIsNone(prefill["dps"])
        decode = llama_rates.project(self.row, [slot(decoded=1, processed=8000)], 102)
        self.assertEqual(decode["state"], "generating")
        self.assertIsNone(decode["dps"])

    def test_fast_poll_is_coalesced_and_old_process_completions_are_excluded(self):
        routes = {"deployments": {"chat": {"base_url": "http://example", "profile": "profile.json"}}}
        completed = [{"deployment_id": "chat", "completed_ms": 99999, "tps": 10},
                     {"deployment_id": "chat", "completed_ms": 100001, "tps": 80}]
        with patch.object(llama_rates.registry, "load", return_value=routes), \
             patch.object(llama_rates.registry, "kind", return_value="chat"), \
             patch.object(llama_rates.manager, "key", return_value="key"), \
             patch.object(llama_rates.manager, "_backend_key", return_value="key"), \
             patch.object(llama_rates, "profile_settings", return_value={}), \
             patch.object(llama_rates, "_get", side_effect=[{"completed": completed}, [slot(decoded=5)]]) as get:
            result = llama_rates.snapshot([self.row])
            self.assertEqual(result["chat"]["completed_rates"], completed[1:])
            self.assertIs(llama_rates.snapshot([self.row]), result)
            self.assertEqual(get.call_count, 2)
